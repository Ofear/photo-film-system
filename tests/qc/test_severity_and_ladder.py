"""The severity model, the verdict decision and the repair ladder."""

from __future__ import annotations

import pytest

from pfs_contracts.domain import (
    BrightnessClass,
    EntryMode,
    OccluderKind,
    QCMetric,
    QCVerdict,
    Severity,
)
from pfs_qc.ladder import (
    LADDER,
    MIN_DURATION_S,
    NEVER_AUTO_ACCEPT,
    plan_repairs,
    spend_cap_multiplier,
)
from pfs_qc.severity import SEVERITY_BY_METRIC, decide_verdict, worst_of
from pfs_qc.thresholds import MAX_REPAIRS_PER_CLIP, MAX_SPEND_MULTIPLIER
from pfs_qc.types import MetricName, Reason, metric

from .conftest import make_spec


def failing(
    name: MetricName, severity: Severity, reason: Reason, *, suppressed: bool = False
) -> QCMetric:
    """A failed contract `QCMetric`, built through QC's narrowing factory."""
    return metric(
        name,
        value=1.0,
        passed=False,
        severity=severity,
        reason=reason,
        suppressed=suppressed,
    )


# --- The severity table -------------------------------------------------------------
def test_the_documented_severity_mapping_is_encoded():
    # docs/04 §3: 5, 9, 10 blocking; 1, 2, 3, 6 degrading; 4, 11 cosmetic unless extreme.
    assert SEVERITY_BY_METRIC[MetricName.DISSOLVE] is Severity.BLOCKING
    assert SEVERITY_BY_METRIC[MetricName.OUTPUT_SAFETY] is Severity.BLOCKING
    assert SEVERITY_BY_METRIC[MetricName.TEXT_INTEGRITY] is Severity.BLOCKING
    for name in (
        MetricName.JOIN,
        MetricName.BRIGHTNESS_DRIFT,
        MetricName.FREEZE,
        MetricName.COVERAGE,
    ):
        assert SEVERITY_BY_METRIC[name] is Severity.DEGRADING
    assert SEVERITY_BY_METRIC[MetricName.MEAN_MOTION] is Severity.COSMETIC
    assert SEVERITY_BY_METRIC[MetricName.DEAD_HOLD] is Severity.COSMETIC


def test_every_metric_has_a_severity():
    assert set(SEVERITY_BY_METRIC) == set(MetricName)


def test_worst_of_ranks_rather_than_counts():
    """Severity ranking, not violation counting.

    Three degrading findings must not outrank one blocking one, and -- the case that
    mattered in the reference film -- many degrading findings must not become blocking.
    """
    many_degrading = [
        failing(MetricName.JOIN, Severity.DEGRADING, Reason.JOIN_TOO_HIGH),
        failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES),
        failing(MetricName.COVERAGE, Severity.DEGRADING, Reason.COVERAGE_NO_BUILD),
    ]
    assert worst_of(many_degrading) is Severity.DEGRADING
    assert (
        worst_of([*many_degrading, failing(MetricName.DISSOLVE, Severity.BLOCKING, Reason.DISSOLVE_BLEND)])
        is Severity.BLOCKING
    )


def test_worst_of_ignores_suppressed_findings():
    findings = [failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES, suppressed=True)]
    assert worst_of(findings) is None


def test_worst_of_returns_none_when_everything_passed():
    assert worst_of([metric(MetricName.JOIN, value=2.0)]) is None


# --- The verdict --------------------------------------------------------------------
def test_a_clean_clip_passes():
    assert decide_verdict([], repairs_remaining=3, repair_available=False) is QCVerdict.PASS


def test_cosmetic_failures_never_block():
    findings = [failing(MetricName.DEAD_HOLD, Severity.COSMETIC, Reason.DEAD_HOLD_TOO_LONG)]
    assert decide_verdict(findings, repairs_remaining=0, repair_available=True) is QCVerdict.PASS


def test_a_degrading_clip_repairs_while_the_budget_lasts():
    findings = [failing(MetricName.JOIN, Severity.DEGRADING, Reason.JOIN_TOO_HIGH)]
    assert decide_verdict(findings, repairs_remaining=2, repair_available=True) is QCVerdict.REPAIR


def test_a_degrading_clip_is_accepted_once_the_budget_is_spent():
    """The two deliberately-kept flawed clips (AC-G-04).

    Every alternative broke a harder rule, so the engine accepts with a warning rather than
    burning more of the user's credits chasing a worse outcome.
    """
    findings = [failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES)]
    assert decide_verdict(findings, repairs_remaining=0, repair_available=True) is QCVerdict.PASS


def test_a_blocking_clip_is_never_accepted():
    findings = [failing(MetricName.DISSOLVE, Severity.BLOCKING, Reason.DISSOLVE_BLEND)]
    assert decide_verdict(findings, repairs_remaining=0, repair_available=True) is QCVerdict.ESCALATE
    assert decide_verdict(findings, repairs_remaining=3, repair_available=True) is QCVerdict.REPAIR


def test_a_blocking_clip_escalates_when_no_repair_rule_exists():
    findings = [failing(MetricName.DISSOLVE, Severity.BLOCKING, Reason.DISSOLVE_BLEND)]
    assert (
        decide_verdict(findings, repairs_remaining=3, repair_available=False) is QCVerdict.ESCALATE
    )


# --- The ladder ---------------------------------------------------------------------
def test_every_failing_reason_has_a_ladder_entry():
    """A reason with no rung is a dead end: QC would reject a clip and offer nothing."""
    decided = {
        r
        for r in Reason
        if r not in {Reason.OK, Reason.SUPPRESSED, Reason.NOT_MEASURABLE}
    }
    assert decided == set(LADDER)


def test_the_ladder_never_writes_prose():
    """**The boundary test.** S5 renders every word that reaches a video model.

    A repair carries rule ids, enum values and flags. If a sentence ever appears here, the
    section boundary has leaked -- so no directive or patch value may look like prose.
    """
    spec = make_spec(occluder_kind=OccluderKind.PARTICLE, brightness=BrightnessClass.DARK)
    for reason, rungs in LADDER.items():
        finding = failing(MetricName.DISSOLVE, Severity.BLOCKING, reason)
        for rung in rungs:
            request = rung(spec, finding)
            if request is None:
                continue
            for value in list(request.directives.values()) + list(request.spec_patch.values()):
                for text in _strings(value):
                    assert " " not in text, f"{request.rule} carries prose: {text!r}"


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    return []


def test_rule_ids_are_stable_and_namespaced():
    spec = make_spec()
    finding = failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES)
    requests = plan_repairs([finding], spec)
    assert requests[0].rule == "freeze.reduce_duration"
    assert requests[0].created_by == "repair:freeze.reduce_duration"


def test_the_ladder_climbs_with_each_attempt():
    spec = make_spec()
    finding = failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES)
    rules = [plan_repairs([finding], spec, attempt=a)[0].rule for a in range(3)]
    assert rules == [
        "freeze.reduce_duration",
        "freeze.action_per_person",
        "freeze.split_into_two_clips",
    ]


def test_the_ladder_stops_at_the_cap():
    """The retry budget is the user's. Every attempt is billed, so the cap is hard."""
    spec = make_spec()
    finding = failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES)
    assert plan_repairs([finding], spec, attempt=MAX_REPAIRS_PER_CLIP) == ()


def test_shortening_never_goes_below_the_floor():
    spec = make_spec(duration_s=MIN_DURATION_S)
    finding = failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES)
    # Rung 1 is unavailable at the floor, so the ladder skips to a rung that helps.
    request = plan_repairs([finding], spec)[0]
    assert request.rule != "freeze.reduce_duration"


def test_shortening_respects_the_floor_when_it_does_apply():
    spec = make_spec(duration_s=5)
    finding = failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES)
    assert plan_repairs([finding], spec)[0].spec_patch == {"duration_s": 4}


def test_blocking_repairs_are_requested_before_degrading_ones():
    # No point shortening a clip that is about to be thrown away.
    findings = [
        failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES),
        failing(MetricName.DISSOLVE, Severity.BLOCKING, Reason.OCCLUDER_MISSING),
    ]
    requests = plan_repairs(findings, make_spec())
    assert requests[0].rule.startswith("dissolve.")


def test_the_dissolve_ladder_swaps_to_a_solid_occluder_first():
    spec = make_spec(occluder_kind=None)
    finding = failing(MetricName.DISSOLVE, Severity.BLOCKING, Reason.OCCLUDER_MISSING)
    patch = plan_repairs([finding], spec)[0].spec_patch
    assert patch["occluder"]["kind"] == OccluderKind.CLOTH.value  # type: ignore[index]
    assert patch["occluder"]["coverage"] == "full_frame"  # type: ignore[index]


def test_the_dissolve_ladder_prefers_motion_blur_at_rung_two():
    # Structurally immune: there is no moment where two scenes can be co-present.
    finding = failing(MetricName.DISSOLVE, Severity.BLOCKING, Reason.DISSOLVE_BLEND)
    request = plan_repairs([finding], make_spec(), attempt=1)[0]
    assert request.directives["preferred_kind"] == OccluderKind.MOTION_BLUR.value


def test_the_coverage_ladder_forces_a_frame_edge_entry_for_a_missing_prop():
    """The clip_19 fix: the milk pour never appeared twice, because a prop asserted as
    already present in an immutable first frame is not there."""
    spec = make_spec(entry=EntryMode.NATIVE_TO_SCENE)
    finding = failing(MetricName.COVERAGE, Severity.DEGRADING, Reason.COVERAGE_PEAK_TOO_DARK)
    request = plan_repairs([finding], spec)[0]
    assert request.rule == "coverage.force_frame_edge_entry"
    assert request.spec_patch["occluder"]["entry"] == EntryMode.FROM_FRAME_EDGE.value  # type: ignore[index]


def test_the_coverage_ladder_skips_the_entry_fix_when_entry_is_already_frame_edge():
    spec = make_spec(entry=EntryMode.FROM_FRAME_EDGE)
    finding = failing(MetricName.COVERAGE, Severity.DEGRADING, Reason.COVERAGE_PEAK_TOO_DARK)
    assert plan_repairs([finding], spec)[0].rule == "coverage.densify_occluder"


def test_the_dead_hold_ladder_brightens_a_dark_occluder():
    spec = make_spec(brightness=BrightnessClass.DARK)
    finding = failing(MetricName.DEAD_HOLD, Severity.COSMETIC, Reason.DEAD_HOLD_TOO_LONG)
    request = plan_repairs([finding], spec)[0]
    assert request.spec_patch["occluder"]["brightness_class"] == BrightnessClass.BRIGHT.value  # type: ignore[index]


def test_the_safety_ladder_forbids_object_contents_for_a_food_defect():
    """The cheeseburger was never requested -- the model added it."""
    finding = failing(MetricName.OUTPUT_SAFETY, Severity.BLOCKING, Reason.NON_KOSHER_CONTENT)
    request = plan_repairs([finding], make_spec())[0]
    assert request.directives["forbid_object_contents"] is True


def test_the_text_ladder_forces_resolution_and_capitals():
    # Hebrew garbles at 768P and lowercase Latin scrambles.
    finding = failing(MetricName.TEXT_INTEGRITY, Severity.BLOCKING, Reason.TEXT_MISMATCH)
    request = plan_repairs([finding], make_spec())[0]
    assert request.directives == {"resolution": "max", "latin_case": "upper"}


def test_safety_reasons_are_marked_never_auto_accept():
    assert Reason.NON_KOSHER_CONTENT in NEVER_AUTO_ACCEPT
    assert Reason.FABRICATED_SPEECH in NEVER_AUTO_ACCEPT
    assert Reason.HEADLESS_PEOPLE in NEVER_AUTO_ACCEPT
    assert Reason.JOIN_TOO_HIGH not in NEVER_AUTO_ACCEPT


def test_suppressed_findings_request_no_repairs():
    findings = [failing(MetricName.FREEZE, Severity.DEGRADING, Reason.FROZEN_SAMPLES, suppressed=True)]
    assert plan_repairs(findings, make_spec()) == ()


def test_one_request_per_rule_even_when_two_metrics_share_a_ladder():
    findings = [
        failing(MetricName.JOIN, Severity.DEGRADING, Reason.JOIN_TOO_HIGH),
        failing(MetricName.BRIGHTNESS_DRIFT, Severity.DEGRADING, Reason.BRIGHTNESS_DRIFT_TOO_HIGH),
    ]
    requests = plan_repairs(findings, make_spec())
    assert len({r.rule for r in requests}) == len(requests) == 1


def test_the_spend_cap_is_the_documented_multiple():
    assert spend_cap_multiplier() == MAX_SPEND_MULTIPLIER == pytest.approx(3.0)
