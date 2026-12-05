"""Metrics 3, 4 and 11 -- freeze, mean motion and dead hold.

Never judge motion visually. A frozen tail is a *well-composed* frame, and a 41%-frozen
clip was praised on the strength of its contact sheet (`docs/04 §1`).
"""

from __future__ import annotations

import numpy as np

from pfs_contracts.domain import ClipRole, QCMetric, Severity

from ..thresholds import (
    DEAD_HOLD_BRIGHT_MIN_LUMA,
    DEAD_HOLD_DARK_MAX_LUMA,
    DEAD_HOLD_MAX_S,
    DEAD_HOLD_MAX_SPATIAL_STD,
    EXTREME_MULTIPLIER,
    FREEZE_SAMPLE_COUNT_MAX,
    FREEZE_SAMPLE_MAX,
    MEAN_MOTION_MIN,
)
from ..types import MetricName, Reason, metric
from .signals import longest_true_run


def featureless_frame_mask(spatial_std: np.ndarray) -> np.ndarray:
    """Frames showing a single flat surface, at any brightness.

    This is what a fully-covering occluder looks like from the inside: cloth at luma 214,
    black at luma 2, a cloud at 197 -- all near-uniform. Two consecutive such frames are
    identical, so a freeze detector reads them as a held frame unless they are excluded.
    Real scene frames measured a spatial std of 45-71 on the reference corpus, so the
    threshold has an order of magnitude of headroom.
    """
    return np.asarray(spatial_std) < DEAD_HOLD_MAX_SPATIAL_STD


def dead_frame_mask(luma: np.ndarray, spatial_std: np.ndarray) -> np.ndarray:
    """Frames that show the viewer nothing: extreme luma **and** near-featureless.

    The uniformity term is what separates a dead frame from a bright one. The reference end
    card sits at luma 249 with a spatial std of 28 -- it is bright and full of content, and
    a luma-only test reads its final 1.67s as a dead hold. Genuinely blank frames measured
    a spatial std of 0.2-11.2.
    """
    extreme = (luma < DEAD_HOLD_DARK_MAX_LUMA) | (luma > DEAD_HOLD_BRIGHT_MIN_LUMA)
    return extreme & featureless_frame_mask(spatial_std)


def measure_freeze(
    diffs: np.ndarray,
    *,
    fps: float,
    role: ClipRole,
    occluded_frames: np.ndarray | None = None,
) -> QCMetric:
    """Metric 3. Count motion samples below the freeze floor.

    Two exclusions, both required to fail for the *documented reason* rather than by
    coincidence:

    * `role == END_CARD` suppresses the metric outright -- a frozen tail is correct there.
    * A sample spanning two **featureless** frames is not a freeze, it is an occluder.
      Mid-occlusion the lens shows one flat surface, so consecutive frames are identical
      whatever the surface's brightness. Without this, every fully-covering occluder -- the
      thing a good transition is built on -- reports a freeze: the reference clip_16b drops
      from 5 flagged samples to 3, leaving only its real defect, the black hold.
    """
    if role is ClipRole.END_CARD:
        return metric(
            MetricName.FREEZE,
            value=0.0,
            threshold=float(FREEZE_SAMPLE_COUNT_MAX),
            passed=True,
            severity=Severity.DEGRADING,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )
    below = np.asarray(diffs) < FREEZE_SAMPLE_MAX
    if occluded_frames is not None:
        occluded = np.asarray(occluded_frames, dtype=bool)
        if occluded.size >= 2 and occluded.size == below.size + 1:
            below = below & ~(occluded[:-1] & occluded[1:])
    count = int(below.sum())
    passed = count <= FREEZE_SAMPLE_COUNT_MAX
    return metric(
        MetricName.FREEZE,
        value=float(count),
        threshold=float(FREEZE_SAMPLE_COUNT_MAX),
        passed=passed,
        severity=Severity.DEGRADING,
        reason=Reason.OK if passed else Reason.FROZEN_SAMPLES,
        detail={
            "frozen_seconds": count / fps if fps else 0.0,
            "longest_run_seconds": longest_true_run(below)[1] / fps if fps else 0.0,
        },
    )


def measure_mean_motion(diffs: np.ndarray, *, role: ClipRole) -> QCMetric:
    """Metric 4. Mean of the motion series.

    Cosmetic by default, degrading when extreme: 13.19 on the 41%-frozen clip_14 against
    25.7-32.7 for clean clips. Suppressed for an end card, which is meant to be still.
    """
    if role is ClipRole.END_CARD:
        return metric(
            MetricName.MEAN_MOTION,
            value=0.0,
            threshold=MEAN_MOTION_MIN,
            passed=True,
            severity=Severity.COSMETIC,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )
    series = np.asarray(diffs, dtype=np.float64)
    value = float(series.mean()) if series.size else 0.0
    passed = value > MEAN_MOTION_MIN
    extreme = value * EXTREME_MULTIPLIER < MEAN_MOTION_MIN
    return metric(
        MetricName.MEAN_MOTION,
        value=value,
        threshold=MEAN_MOTION_MIN,
        passed=passed,
        severity=Severity.DEGRADING if (not passed and extreme) else Severity.COSMETIC,
        reason=Reason.OK if passed else Reason.LOW_MEAN_MOTION,
    )


def measure_dead_hold(
    luma: np.ndarray,
    spatial_std: np.ndarray,
    *,
    fps: float,
    deliberate_cut_to_black: bool = False,
) -> QCMetric:
    """Metric 11. Longest run of dead frames, in seconds.

    Reproduces the reference measurement exactly: clip_16b's dark occluder holds 0.67s of
    full black. A deliberate cut to black -- used to hand the next clip an easy start --
    suppresses the metric (`docs/04 §3`).
    """
    mask = dead_frame_mask(np.asarray(luma), np.asarray(spatial_std))
    _, run = longest_true_run(mask)
    seconds = run / fps if fps else 0.0
    if deliberate_cut_to_black:
        return metric(
            MetricName.DEAD_HOLD,
            value=seconds,
            threshold=DEAD_HOLD_MAX_S,
            passed=True,
            severity=Severity.COSMETIC,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )
    passed = seconds < DEAD_HOLD_MAX_S
    extreme = seconds >= DEAD_HOLD_MAX_S * EXTREME_MULTIPLIER
    return metric(
        MetricName.DEAD_HOLD,
        value=seconds,
        threshold=DEAD_HOLD_MAX_S,
        passed=passed,
        severity=Severity.DEGRADING if (not passed and extreme) else Severity.COSMETIC,
        reason=Reason.OK if passed else Reason.DEAD_HOLD_TOO_LONG,
        detail={"dead_frames": float(int(mask.sum()))},
    )
