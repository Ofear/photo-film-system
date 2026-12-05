"""Metrics 1 and 2 -- join quality and brightness drift across the join.

Measured on the reference film: chained clips joined at 2.17-3.35 with a drift of -1.07 to
-2.59; unchained ones at 8.85-15.21. The gap is the whole argument for chaining from the
previous clip's real last frame (`CLAUDE.md` rule 6).
"""

from __future__ import annotations

import numpy as np

from pfs_contracts.domain import ClipRole, QCMetric, Severity

from ..thresholds import BRIGHTNESS_DRIFT_MAX, JOIN_MAX
from ..types import MetricName, Reason, metric
from .signals import mean_abs_diff


def measure_join(
    prev_last: np.ndarray | None,
    first: np.ndarray,
    *,
    role: ClipRole,
) -> QCMetric:
    """Metric 1. Mean absolute difference between the previous clip's last frame and this
    clip's first frame.

    A HARD_CUT is a deliberate discontinuity: there is no join to measure, so the metric is
    suppressed rather than failed (`docs/04 §3`). Blanket rule application is itself a
    defect.
    """
    if role is ClipRole.HARD_CUT:
        return metric(
            MetricName.JOIN,
            value=0.0,
            threshold=JOIN_MAX,
            passed=True,
            severity=Severity.DEGRADING,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )
    if prev_last is None:
        return metric(
            MetricName.JOIN,
            value=0.0,
            threshold=JOIN_MAX,
            passed=True,
            severity=Severity.DEGRADING,
            reason=Reason.NOT_MEASURABLE,
            suppressed=True,
        )
    value = mean_abs_diff(prev_last, first)
    passed = value < JOIN_MAX
    return metric(
        MetricName.JOIN,
        value=value,
        threshold=JOIN_MAX,
        passed=passed,
        severity=Severity.DEGRADING,
        reason=Reason.OK if passed else Reason.JOIN_TOO_HIGH,
    )


def measure_brightness_drift(
    prev_last: np.ndarray | None,
    first: np.ndarray,
    *,
    role: ClipRole,
) -> QCMetric:
    """Metric 2. Signed mean-luma change across the join; judged on magnitude.

    `value` keeps the sign because the direction is what tells a colourist whether the film
    is getting darker or brighter across a run of clips.
    """
    if role is ClipRole.HARD_CUT or prev_last is None:
        return metric(
            MetricName.BRIGHTNESS_DRIFT,
            value=0.0,
            threshold=BRIGHTNESS_DRIFT_MAX,
            passed=True,
            severity=Severity.DEGRADING,
            reason=Reason.SUPPRESSED if role is ClipRole.HARD_CUT else Reason.NOT_MEASURABLE,
            suppressed=True,
        )
    drift = float(first.mean() - prev_last.mean())
    passed = abs(drift) < BRIGHTNESS_DRIFT_MAX
    return metric(
        MetricName.BRIGHTNESS_DRIFT,
        value=drift,
        threshold=BRIGHTNESS_DRIFT_MAX,
        passed=passed,
        severity=Severity.DEGRADING,
        reason=Reason.OK if passed else Reason.BRIGHTNESS_DRIFT_TOO_HIGH,
        detail={"magnitude": abs(drift)},
    )
