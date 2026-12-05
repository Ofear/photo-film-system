"""Metric 5 -- dissolve detection. The only non-trivial metric, and the most expensive to
get wrong: the cross-dissolve is the PowerPoint effect the reference user rejected four
times from four different directions (`CLAUDE.md` rule 4).

It has two arms, because "the scenes blended" arrives in two physically different ways:

**Structural arm (free, deterministic).** A scene change needs solid opaque matter in
motion. If the spec declares no occluder, or declares one that cannot occlude, the output
cannot be anything but a blend -- no decode required. This caught clip_12 (confetti: gaps
mean both scenes visible) and clip_13 (no occluder at all, just a travelling hand).

**Measured arm.** Both scenes' features co-present in the mid window. Measured on the
reference corpus: clip_12's confetti dissolve scores 0.251 while every accepted clip scores
at most 0.086 -- a clean separation with no threshold fitting.

An edge-energy-dip test was built and **discarded**: accepted clips 10 and 21 dip as little
as the rejected ones (0.843 and 0.637 against clip_13's 0.819), so a "did an occluder ever
dominate the frame" test on those numbers would reject correct work. Recorded here because
the discarded attempt is the useful part.
"""

from __future__ import annotations

import numpy as np

from pfs_contracts.domain import (
    BANNED_DEVICE_FAMILIES,
    BANNED_OCCLUDERS,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    QCMetric,
    Severity,
    TransitionSpec,
)

from ..thresholds import DISSOLVE_COPRESENCE_MAX, DISSOLVE_MID_WINDOW_TRIM
from ..types import MetricName, Reason, metric
from .signals import mid_window, structural_similarity


def _is_scene_change(spec: TransitionSpec) -> bool:
    """A clip only needs an occluder when it actually changes scene."""
    return spec.from_photo != spec.to_photo


def check_occluder_structure(spec: TransitionSpec) -> QCMetric | None:
    """The structural arm. Returns a blocking finding, or None when the spec is sound.

    Costs nothing and runs before any decode, which matters because every repair attempt is
    billed to the user (`docs/04 §4`): prevention beats repair.
    """
    if spec.role is ClipRole.HARD_CUT or not _is_scene_change(spec):
        return None

    if spec.device_family in BANNED_DEVICE_FAMILIES:
        # The family-level twin of the banned-occluder check. A PARTICLE or EFFECT *device* is
        # the same defect one level up: clip_12's confetti was both a particle occluder and a
        # particle device, and a spec that names only the family would otherwise slip through.
        return metric(
            MetricName.DISSOLVE,
            value=1.0,
            threshold=DISSOLVE_COPRESENCE_MAX,
            passed=False,
            severity=Severity.BLOCKING,
            reason=Reason.OCCLUDER_CANNOT_OCCLUDE,
        )

    if spec.occluder is None:
        # A continuous move through one space is allowed to have no occluder -- that is what
        # a travel or walk-through *is*, and the ladder's own last rung converts a failing
        # cut into one. Its risk is a visible seam, not a blend, so it is degrading. The
        # reference corpus grades it exactly this way: a rise from the house into the sky
        # with no occluder was rejected as *degrading* (seam at ~2.55s), while a cut between
        # two unrelated rooms with no occluder was blocking.
        continuous = spec.device_family is DeviceFamily.CONTINUOUS_TRAVEL
        return metric(
            MetricName.DISSOLVE,
            value=1.0,
            threshold=DISSOLVE_COPRESENCE_MAX,
            passed=False,
            severity=Severity.DEGRADING if continuous else Severity.BLOCKING,
            reason=Reason.OCCLUDER_MISSING,
        )
    if spec.occluder.kind in BANNED_OCCLUDERS:
        return metric(
            MetricName.DISSOLVE,
            value=1.0,
            threshold=DISSOLVE_COPRESENCE_MAX,
            passed=False,
            severity=Severity.BLOCKING,
            reason=Reason.OCCLUDER_CANNOT_OCCLUDE,
        )
    if spec.occluder.coverage is CoverageMode.PARTIAL:
        return metric(
            MetricName.DISSOLVE,
            value=1.0,
            threshold=DISSOLVE_COPRESENCE_MAX,
            passed=False,
            severity=Severity.BLOCKING,
            reason=Reason.OCCLUDER_PARTIAL_COVERAGE,
        )
    return None


def copresence_series(
    frames: np.ndarray,
    from_anchor: np.ndarray,
    to_anchor: np.ndarray,
) -> np.ndarray:
    """Per-frame `min(similarity to A, similarity to B)`.

    High values mean the frame carries structure from *both* scenes at once, which is what a
    cross-fade is. Taking the minimum is deliberate: a frame that merely resembles its own
    scene scores zero here.
    """
    out = np.empty(frames.shape[0], dtype=np.float64)
    for i, frame in enumerate(frames):
        out[i] = min(
            structural_similarity(frame, from_anchor),
            structural_similarity(frame, to_anchor),
        )
    return out


def measure_dissolve(
    frames: np.ndarray | None,
    *,
    spec: TransitionSpec,
    from_anchor: np.ndarray | None = None,
    to_anchor: np.ndarray | None = None,
) -> QCMetric:
    """Metric 5. Structural arm first -- it is free and it is decisive."""
    structural = check_occluder_structure(spec)
    if structural is not None:
        return structural

    if frames is None or from_anchor is None or to_anchor is None:
        return metric(
            MetricName.DISSOLVE,
            value=0.0,
            threshold=DISSOLVE_COPRESENCE_MAX,
            passed=True,
            severity=Severity.BLOCKING,
            reason=Reason.NOT_MEASURABLE,
            suppressed=True,
        )

    series = copresence_series(frames, from_anchor, to_anchor)
    lo, hi = mid_window(series.size, DISSOLVE_MID_WINDOW_TRIM)
    value = float(series[lo:hi].max()) if hi > lo else 0.0
    passed = value < DISSOLVE_COPRESENCE_MAX
    return metric(
        MetricName.DISSOLVE,
        value=value,
        threshold=DISSOLVE_COPRESENCE_MAX,
        passed=passed,
        severity=Severity.BLOCKING,
        reason=Reason.OK if passed else Reason.DISSOLVE_BLEND,
        detail={
            "peak_frame": float(lo + int(np.argmax(series[lo:hi]))) if hi > lo else 0.0,
            "window_start": float(lo),
            "window_stop": float(hi),
        },
    )
