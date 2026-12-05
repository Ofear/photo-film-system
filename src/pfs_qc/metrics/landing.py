"""Metric 8 -- landing.

**Informational only, and never a reason to fail a clip.** 12-18 is normal, and it is
irrelevant when chaining: the model honours `first_frame` to ~3.5 but lands on `last_frame`
only to ~12.3 (`CLAUDE.md` rule 6). Recorded so the escalation path can show it.

The temptation is to treat a high landing diff as a defect. Doing so would fail clip_20 at
14.82 -- an accepted clip -- for behaviour the model is known not to offer.
"""

from __future__ import annotations

import numpy as np

from pfs_contracts.domain import QCMetric, Severity

from ..types import MetricName, Reason, metric
from .signals import mean_abs_diff


def measure_landing(last: np.ndarray, target: np.ndarray | None) -> QCMetric:
    """Metric 8. Always passes; the number is the product."""
    if target is None:
        return metric(
            MetricName.LANDING,
            value=0.0,
            passed=True,
            severity=Severity.COSMETIC,
            reason=Reason.NOT_MEASURABLE,
            suppressed=True,
        )
    value = mean_abs_diff(np.asarray(last), np.asarray(target))
    return metric(
        MetricName.LANDING,
        value=value,
        threshold=None,
        passed=True,
        severity=Severity.COSMETIC,
        reason=Reason.OK,
        detail={"informational": 1.0},
    )
