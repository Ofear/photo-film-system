"""The severity model and the verdict decision (`docs/04 §3`).

**Severity ranking, not violation counting.** Two flawed clips were deliberately kept in the
reference film because every alternative broke a harder rule: clip_14 shipped 41% frozen and
clip_16b shipped with 0.67s of full black. An engine that counted violations would have
rejected both and burned credits chasing a worse outcome.

So the arithmetic here is deliberately not a sum. A clip is unshippable only if something
*blocking* fired; degrading findings buy repair attempts while the user's budget lasts and
are then accepted with a warning that gets surfaced.
"""

from __future__ import annotations

from collections.abc import Sequence

from pfs_contracts.domain import QCMetric, QCVerdict, Severity

from .types import MetricName

#: `docs/04 §3`: metrics 5, 9, 10 blocking; 1, 2, 3, 6 degrading; 4, 11 cosmetic unless
#: extreme. Metrics 7 and 8 are absent from that mapping and are graded from the corpus below.
SEVERITY_BY_METRIC: dict[MetricName, Severity] = {
    MetricName.JOIN: Severity.DEGRADING,
    MetricName.BRIGHTNESS_DRIFT: Severity.DEGRADING,
    MetricName.FREEZE: Severity.DEGRADING,
    MetricName.MEAN_MOTION: Severity.COSMETIC,
    MetricName.DISSOLVE: Severity.BLOCKING,
    MetricName.COVERAGE: Severity.DEGRADING,
    #: Metric 7 is absent from the `docs/04 §3` mapping, so it is graded from the corpus: the
    #: reference clip_23 was rejected as **degrading** for exactly this defect (a cloud
    #: replaced the frame instead of wiping behind a locked logo). A drifting logo is visibly
    #: worse but shippable, and it is not in the blocking list -- which is policy violations,
    #: fabricated speech or faces, text corruption, and headless or deformed people.
    MetricName.OBJECT_LOCK: Severity.DEGRADING,
    MetricName.LANDING: Severity.COSMETIC,
    MetricName.OUTPUT_SAFETY: Severity.BLOCKING,
    MetricName.TEXT_INTEGRITY: Severity.BLOCKING,
    MetricName.DEAD_HOLD: Severity.COSMETIC,
}


def worst_of(findings: Sequence[QCMetric]) -> Severity | None:
    """The highest severity among *active* failures, or None when nothing failed."""
    active = [f for f in findings if not f.passed and not f.suppressed]
    for level in (Severity.BLOCKING, Severity.DEGRADING, Severity.COSMETIC):
        if any(f.severity is level for f in active):
            return level
    return None


def decide_verdict(
    findings: Sequence[QCMetric],
    *,
    repairs_remaining: int,
    repair_available: bool,
) -> QCVerdict:
    """PASS, REPAIR or ESCALATE.

    The budget is the user's and they set it (`docs/04 §4`). Every repair attempt is billed,
    so the engine stops at the cap rather than continuing -- an auto-retry loop spending
    someone else's credits without disclosure is the worst behaviour this component could
    have.
    """
    worst = worst_of(findings)
    if worst is None or worst is Severity.COSMETIC:
        return QCVerdict.PASS
    can_repair = repairs_remaining > 0 and repair_available
    if worst is Severity.BLOCKING:
        # Never accept. Repair while the budget allows, then hand it to the human.
        return QCVerdict.REPAIR if can_repair else QCVerdict.ESCALATE
    # Degrading: repair while the budget allows, then accept with a surfaced warning.
    return QCVerdict.REPAIR if can_repair else QCVerdict.PASS
