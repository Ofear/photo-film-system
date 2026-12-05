"""Metrics 6 and 6b -- did the occluder actually cover the lens?

**This is the subtle one, and the canary for the whole engine.**

A vapour occluder's interior peaks at ~201 brightness where cloth peaks at 213, and that is
*correct*. Judging a cloud by peak brightness throws away the clip the reference user called
"perfect". Getting this wrong does not merely cost money -- it makes the engine reject
correct work, which is far worse than letting a flaw through (`CLAUDE.md`, "two things most
likely to be got wrong", item 2).

So the variant is selected by what the occluder *is*, not by how bright someone labelled it:

* `VAPOUR` -> 6b, always, whatever its `brightness_class`. A bright cloud is still a cloud,
  and routing on `brightness_class` alone is precisely the mistake that rejects clip_22c.
* `DARK` -> 6b. There is no bright peak to find.
* everything else -> 6a, a peak-brightness test.
* `MOTION_BLUR` -> not measured. A whip pan has no occluder region to grow; it is
  structurally immune (`docs/04 §4`) and measuring it flags the best clip in the reference
  film for a defect it cannot have.

Measured here at the analysis basis: cloth 214.1, the working milk pour 204.1, the vapour
pass **197.5** (recorded 201), and the milk that never rendered 118.1. A literal `> 200`
gate passes the first two, correctly fails the last -- and rejects the vapour pass. That is
the trap, and it is why 6b never looks at brightness at all.
"""

from __future__ import annotations

import numpy as np

from pfs_contracts.domain import (
    BrightnessClass,
    ClipRole,
    OccluderKind,
    QCMetric,
    Severity,
    TransitionSpec,
)

from ..thresholds import (
    COVERAGE_BRIGHT_PEAK_MIN,
    COVERAGE_BUILD_MIN,
    COVERAGE_BUILD_RISE_MIN,
    COVERAGE_REGION_TOLERANCE,
)
from ..types import MetricName, Reason, metric
from .signals import dominant_region_fraction, monotone_build


def uses_build_variant(spec: TransitionSpec) -> bool:
    """True when metric **6b** applies: judge on build-up, never on peak brightness."""
    occ = spec.occluder
    if occ is None:
        return False
    return occ.kind is OccluderKind.VAPOUR or occ.brightness_class is BrightnessClass.DARK


def is_exempt(spec: TransitionSpec) -> bool:
    """Occluders with no measurable region: motion blur, hard cuts, same-scene clips."""
    if spec.role is ClipRole.HARD_CUT or spec.occluder is None:
        return True
    if spec.occluder.kind is OccluderKind.MOTION_BLUR:
        return True
    return spec.from_photo == spec.to_photo


def occluder_region_series(frames: np.ndarray) -> np.ndarray:
    """Per-frame fraction of the lens covered by the dominant surface.

    Brightness-free by construction -- this is what makes 6b safe for a dark or a vapour
    occluder alike.
    """
    return np.array(
        [dominant_region_fraction(f, tolerance=COVERAGE_REGION_TOLERANCE) for f in frames],
        dtype=np.float64,
    )


def measure_coverage(
    frames: np.ndarray,
    luma: np.ndarray,
    *,
    spec: TransitionSpec,
) -> QCMetric:
    """Metric 6 (bright peak) or 6b (progressive build), selected by the occluder."""
    if is_exempt(spec):
        return metric(
            MetricName.COVERAGE,
            value=0.0,
            passed=True,
            severity=Severity.DEGRADING,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )

    if uses_build_variant(spec):
        series = occluder_region_series(frames)
        build, peak_index, rise = monotone_build(series)
        passed = build >= COVERAGE_BUILD_MIN and rise >= COVERAGE_BUILD_RISE_MIN
        return metric(
            MetricName.COVERAGE,
            value=build,
            threshold=COVERAGE_BUILD_MIN,
            passed=passed,
            severity=Severity.DEGRADING,
            reason=Reason.OK if passed else Reason.COVERAGE_NO_BUILD,
            detail={
                "variant": 6.5,  # 6b
                "region_peak": float(series[peak_index]) if series.size else 0.0,
                "peak_frame": float(peak_index),
                "rise": rise,
                #: Recorded, never thresholded. This is the number that must NOT decide.
                "luma_peak": float(np.max(luma)) if len(luma) else 0.0,
            },
        )

    peak = float(np.max(luma)) if len(luma) else 0.0
    passed = peak > COVERAGE_BRIGHT_PEAK_MIN
    series = occluder_region_series(frames)
    build, peak_index, rise = monotone_build(series)
    return metric(
        MetricName.COVERAGE,
        value=peak,
        threshold=COVERAGE_BRIGHT_PEAK_MIN,
        passed=passed,
        severity=Severity.DEGRADING,
        reason=Reason.OK if passed else Reason.COVERAGE_PEAK_TOO_DARK,
        detail={
            "variant": 6.0,
            "region_peak": float(series[peak_index]) if series.size else 0.0,
            "build": build,
        },
    )
