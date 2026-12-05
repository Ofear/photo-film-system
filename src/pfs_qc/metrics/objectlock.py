"""Metric 7 -- object lock.

When a spec claims something stays put (a logo the world wipes past behind it), the claim is
checkable: track the region's centroid and area and require both to be effectively constant.

Measured on the reference end card: the locked emblem held its centroid to a standard
deviation of 0.018px across 1.42s with an area standard deviation of 1.8px out of ~135000.
"Pixel-stationary" is not a figure of speech -- a real lock is numerically exact, so the
threshold has enormous headroom and does not need fitting.
"""

from __future__ import annotations

import numpy as np

from pfs_contracts.domain import QCMetric, Severity

from ..thresholds import (
    OBJECT_LOCK_AREA_STD_FRACTION_MAX,
    OBJECT_LOCK_CENTROID_STD_MAX,
    OBJECT_LOCK_MIN_SPAN_S,
)
from ..types import LockRegion, MetricName, Reason, metric


def track_region(frames: np.ndarray, *, max_luma: float) -> tuple[np.ndarray, np.ndarray]:
    """Per-frame `(centroids, areas)` of the tracked region.

    Centroid is NaN for a frame where the region is absent, which keeps a missing region
    from masquerading as a stationary one at the origin.
    """
    centroids = np.full((frames.shape[0], 2), np.nan, dtype=np.float64)
    areas = np.zeros(frames.shape[0], dtype=np.float64)
    for i, frame in enumerate(frames):
        mask = frame < max_luma
        count = int(mask.sum())
        areas[i] = float(count)
        if count < 10:
            continue
        ys, xs = np.nonzero(mask)
        centroids[i] = (xs.mean(), ys.mean())
    return centroids, areas


def longest_locked_span(
    centroids: np.ndarray,
    areas: np.ndarray,
    *,
    min_frames: int,
) -> tuple[int, int]:
    """`(start, stop)` of the longest span holding centroid and area effectively constant.

    Grown greedily from each start rather than searched exhaustively: a lock is a contiguous
    tail in practice, and the quadratic scan buys nothing.
    """
    n = centroids.shape[0]
    best = (0, 0)
    start = 0
    while start < n:
        if np.isnan(centroids[start, 0]):
            start += 1
            continue
        stop = start + 1
        while stop < n and not np.isnan(centroids[stop, 0]):
            window_c = centroids[start : stop + 1]
            window_a = areas[start : stop + 1]
            area_mean = max(float(window_a.mean()), 1.0)
            if (
                float(window_c[:, 0].std()) <= OBJECT_LOCK_CENTROID_STD_MAX
                and float(window_c[:, 1].std()) <= OBJECT_LOCK_CENTROID_STD_MAX
                and float(window_a.std()) / area_mean <= OBJECT_LOCK_AREA_STD_FRACTION_MAX
            ):
                stop += 1
            else:
                break
        if (stop - start) > (best[1] - best[0]):
            best = (start, stop)
        start = max(stop, start + 1)
    if (best[1] - best[0]) < min_frames:
        return best[0], best[0]
    return best


def measure_object_lock(
    frames: np.ndarray,
    *,
    fps: float,
    region: LockRegion | None,
) -> QCMetric:
    """Metric 7. Only measured when the spec actually claims a lock."""
    if region is None:
        return metric(
            MetricName.OBJECT_LOCK,
            value=0.0,
            passed=True,
            severity=Severity.DEGRADING,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )

    centroids, areas = track_region(frames, max_luma=region.max_luma)
    min_frames = max(2, round(OBJECT_LOCK_MIN_SPAN_S * fps))
    start, stop = longest_locked_span(centroids, areas, min_frames=min_frames)
    span_s = (stop - start) / fps if fps else 0.0
    passed = span_s >= region.expected_span_s

    detail = {"span_seconds": span_s, "expected_span_seconds": region.expected_span_s}
    if stop > start:
        window = centroids[start:stop]
        detail |= {
            "centroid_x": float(window[:, 0].mean()),
            "centroid_y": float(window[:, 1].mean()),
            "centroid_x_std": float(window[:, 0].std()),
            "centroid_y_std": float(window[:, 1].std()),
            "area_std": float(areas[start:stop].std()),
        }
    return metric(
        MetricName.OBJECT_LOCK,
        value=span_s,
        threshold=region.expected_span_s,
        passed=passed,
        severity=Severity.DEGRADING,
        reason=Reason.OK if passed else Reason.OBJECT_LOCK_DRIFTED,
        detail=detail,
    )
