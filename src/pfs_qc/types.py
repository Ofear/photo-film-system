"""QC-local types, and the enum vocabulary behind the contract's string fields.

Since the CCR landed, the result types live in `pfs_contracts.domain`: `QCMetric` (now with
`reason`, `detail` and `suppressed`), `QCReport`, `FrameSample` and `FrameFinding`. This module
keeps only what has no contract equivalent:

* `MetricName` and `Reason` -- the closed vocabularies QC writes into the contract's open
  `name` and `reason` strings. S1 typed those `str` deliberately so QC can add a reason code
  without a contract change; keeping the enum on this side gives us exhaustiveness checks and
  typo safety without closing the contract.
* `RepairRequest` -- the contract carries repair *rule ids* only. The structural patch and the
  directives stay here, because they are QC's request to S5/S6 rather than part of the verdict.
* `QCContext` and `LockRegion` -- QC's inputs.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from pfs_contracts.domain import (
    ClipRole,
    ModelPayload,
    PersonFacts,
    QCMetric,
    QCReport,
    Severity,
    TransitionSpec,
)


class MetricName(StrEnum):
    """The 11 metrics of `docs/04 §2`. 6 and 6b share a name; the variant is in `reason`."""

    JOIN = "join"  # 1
    BRIGHTNESS_DRIFT = "brightness_drift"  # 2
    FREEZE = "freeze"  # 3
    MEAN_MOTION = "mean_motion"  # 4
    DISSOLVE = "dissolve"  # 5
    COVERAGE = "coverage"  # 6 / 6b
    OBJECT_LOCK = "object_lock"  # 7
    LANDING = "landing"  # 8
    OUTPUT_SAFETY = "output_safety"  # 9
    TEXT_INTEGRITY = "text_integrity"  # 10
    DEAD_HOLD = "dead_hold"  # 11


class Reason(StrEnum):
    """Why a metric failed. This is the field AC-G-01 grades: rejecting for the wrong reason
    means the metric is coincidentally right and will misfire on new material."""

    OK = "ok"
    SUPPRESSED = "suppressed"
    NOT_MEASURABLE = "not_measurable"

    JOIN_TOO_HIGH = "join_too_high"
    BRIGHTNESS_DRIFT_TOO_HIGH = "brightness_drift_too_high"

    FROZEN_SAMPLES = "frozen_samples"
    LOW_MEAN_MOTION = "low_mean_motion"

    #: Both scenes measurably co-present in the mid window: an actual cross-dissolve.
    DISSOLVE_BLEND = "dissolve_blend"
    #: A scene change with no occluder declared at all (clip_13's travelling hand).
    OCCLUDER_MISSING = "occluder_missing"
    #: Particles or light asked to do a transition's work (clip_12 confetti, clip_16 bloom).
    OCCLUDER_CANNOT_OCCLUDE = "occluder_cannot_occlude"
    #: PARTIAL coverage outside a HARD_CUT leaves both scenes visible.
    OCCLUDER_PARTIAL_COVERAGE = "occluder_partial_coverage"

    COVERAGE_PEAK_TOO_DARK = "coverage_peak_too_dark"
    COVERAGE_NO_BUILD = "coverage_no_build"

    OBJECT_LOCK_DRIFTED = "object_lock_drifted"

    POLICY_CONTENT = "policy_content"
    NON_KOSHER_CONTENT = "non_kosher_content"
    HEADLESS_PEOPLE = "headless_people"
    DEFORMED_PEOPLE = "deformed_people"
    FABRICATED_SPEECH = "fabricated_speech"
    UNSTATED_PHYSICS = "unstated_physics"

    TEXT_MISMATCH = "text_mismatch"

    DEAD_HOLD_TOO_LONG = "dead_hold_too_long"


#: Reasons that are not failures: a metric that passed, was switched off by a context
#: override, or had no input to measure.
NON_FAILURE_REASONS: frozenset[Reason] = frozenset(
    {Reason.OK, Reason.SUPPRESSED, Reason.NOT_MEASURABLE}
)


def metric(
    name: MetricName,
    value: float,
    *,
    threshold: float | None = None,
    passed: bool = True,
    severity: Severity = Severity.COSMETIC,
    reason: Reason = Reason.OK,
    detail: dict[str, float] | None = None,
    suppressed: bool = False,
) -> QCMetric:
    """Build a contract `QCMetric` from QC's internal enums.

    Every metric goes through here so the enum-to-string narrowing happens in exactly one
    place. `QCMetric.name` and `.reason` are open strings by design; this keeps the writing
    side closed without closing the contract.
    """
    return QCMetric(
        name=name.value,
        value=value,
        threshold=threshold,
        passed=passed,
        severity=severity,
        reason=reason.value,
        detail=detail or {},
        suppressed=suppressed,
    )


def reason_of(m: QCMetric) -> Reason:
    """The metric's reason as a `Reason`.

    Raises on an unknown code rather than returning a default: a reason QC does not recognise
    means the ladder has no rung for it, and silently mapping it to `OK` would turn a failure
    into a pass.
    """
    return Reason(m.reason)


def metric_name_of(m: QCMetric) -> MetricName:
    return MetricName(m.name)


def failures(report: QCReport) -> tuple[QCMetric, ...]:
    """Metrics that actually failed. Suppressed ones are excluded -- a context override means
    the metric does not apply, so it is not a defect."""
    return tuple(m for m in report.metrics if not m.passed and not m.suppressed)


def reasons_of(report: QCReport) -> tuple[Reason, ...]:
    return tuple(reason_of(m) for m in failures(report))


def has_reason(report: QCReport, reason: Reason) -> bool:
    return reason in reasons_of(report)


def find(report: QCReport, name: MetricName) -> QCMetric | None:
    """`QCReport.find` by `MetricName` rather than by raw string."""
    return report.find(name.value)


def suppressed_metrics(report: QCReport) -> tuple[QCMetric, ...]:
    """Which metrics a context override switched off, so an operator can see the overrides
    that were applied rather than guessing why a metric is absent."""
    return tuple(m for m in report.metrics if m.suppressed)


class RepairRequest(BaseModel):
    """A repair requested **by rule**. Carries no prose.

    Kept local because the contract's `QCReport.repair_requests` carries rule *ids* only,
    which is the right shape for a verdict: a consumer that merely reports what happened needs
    the id, and only S6 -- which actually applies the change -- needs the patch. S6 gets the
    full objects from `pfs_qc.repairs_for(report, spec, attempt)`.

    S5 owns every word that reaches a video model (`docs/08 §7` item 2). This type names a rule
    and supplies structured parameters; if a sentence ever appears in `params`, the boundary has
    leaked.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Stable id, e.g. "freeze.reduce_duration". Recorded as `created_by = 'repair:<rule>'`.
    rule: str
    #: Which finding asked for it.
    reason: Reason
    #: 1-based rung of the ladder.
    rung: int
    #: Structural patch to apply to the `TransitionSpec` (field -> new value). May be empty
    #: when the repair is a directive for S5 rather than a field change.
    spec_patch: dict[str, object] = Field(default_factory=dict)
    #: Structured directives for S5's compiler. Keys and enum values only, never sentences.
    directives: dict[str, object] = Field(default_factory=dict)

    @property
    def created_by(self) -> str:
        return f"repair:{self.rule}"


class LockRegion(BaseModel):
    """A region the spec claims stays pixel-locked (metric 7)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Luma below this marks the tracked region (a dark emblem on a bright card).
    max_luma: float = 128.0
    #: Expected duration of the lock, in seconds.
    expected_span_s: float = 1.0


class QCContext(BaseModel):
    """Everything QC needs besides the decoded frames.

    Supplied by the generation worker (S6), which is the only component that knows whether a
    chain frame exists yet. The context flags are not optional niceties: blanket rule
    application is itself a defect (`docs/04 §3`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    clip_id: str
    transition: TransitionSpec

    #: Previous clip's real extracted last frame. Absent for the first clip of a film.
    prev_last_frame: Path | None = None
    #: The anchor this clip is meant to land on (metric 8, informational).
    target_anchor: Path | None = None
    #: The two scene anchors, for the dissolve co-presence measurement (metric 5).
    from_anchor: Path | None = None
    to_anchor: Path | None = None

    #: Set when the plan deliberately cuts to black to hand the next clip an easy start.
    #: Suppresses metric 11 (`docs/04 §3`). Defaults False: metric 11 never blocks, so an
    #: unset flag costs a warning, while a wrongly-set one hides a real dead hold.
    deliberate_cut_to_black: bool = False

    #: Strings metric 10 must find verbatim.
    expected_texts: tuple[str, ...] = ()
    #: Region metric 7 checks, when the spec claims a lock.
    lock_region: LockRegion | None = None
    #: People the resolved first frame contained, for the headless check's expectations.
    expected_people: tuple[PersonFacts, ...] = ()

    #: The compiled request that actually produced this clip, so metric 9 can scan the
    #: finished prose for fabricated speech without a model call. The prompt digest is not
    #: echoed back on the report: whoever holds the payload can compute
    #: `ModelPayload.prompt_sha256` themselves, and QC restating it would be a second copy to
    #: keep in sync.
    payload: ModelPayload | None = None

    repairs_used: int = 0
    max_repairs: int = 3

    @property
    def role(self) -> ClipRole:
        return self.transition.role

    @property
    def repairs_remaining(self) -> int:
        return max(0, self.max_repairs - self.repairs_used)

    @property
    def is_chained(self) -> bool:
        return self.prev_last_frame is not None
