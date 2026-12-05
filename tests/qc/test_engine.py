"""The engine: all 11 metrics over one generation, plus the report."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pfs_contracts.domain import (
    BrightnessClass,
    ClipRole,
    OccluderKind,
    QCMetric,
    QCReport,
    QCVerdict,
    Severity,
)
from pfs_qc import (
    CleanFrameInspector,
    LockRegion,
    MetricName,
    RecordedFrameInspector,
    evaluate,
    evaluate_file,
    explain,
    repairs_for,
    suppressed_reasons,
)
from pfs_qc.decode import DecodedClip
from pfs_qc.inspector import vision_finding
from pfs_qc.types import Reason, failures, find, has_reason, reason_of

from .conftest import frozen_clip, make_context, make_spec, requires_corpus, synthetic_clip


def _anchors(seed: int = 21) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    return (
        rng.uniform(0, 255, size=(180, 320)).astype(np.float32),
        rng.uniform(0, 255, size=(180, 320)).astype(np.float32),
    )


def test_every_metric_appears_in_the_report():
    """All 11 metrics, every time. A metric that silently vanished would look like a pass."""
    report = evaluate(synthetic_clip(), make_context())
    assert len(report.metrics) == 11
    assert {MetricName(m.name) for m in report.metrics} == set(MetricName)


def _clean_transition_clip(n: int = 24) -> DecodedClip:
    """A well-formed transition: scene A, a bright occluder sweeping fully across, scene B.

    Built to be clean on every metric at once, which is what makes it a useful baseline: if a
    change starts failing this clip, the change rejects correct work.
    """
    rng = np.random.default_rng(31)
    a, b = _anchors()
    frames = np.empty((n, 180, 320), dtype=np.float32)
    for i in range(n):
        # The occluder enters at frame 6, covers fully around 13, and clears by 18.
        progress = (i - 6) / 7.0
        base = a if i < 12 else b
        frame = np.clip(base + rng.normal(0, 12, size=base.shape), 0, 255)
        if 0.0 <= progress <= 2.0:
            cut = int(320 * min(1.0, progress if progress <= 1.0 else 2.0 - progress))
            edge = slice(None, cut) if progress <= 1.0 else slice(320 - cut, None)
            frame[:, edge] = 214.0
        frames[i] = frame
    return DecodedClip(frames=frames, fps=6.0)


def test_a_clean_clip_passes_with_no_repairs():
    a, b = _anchors()
    report = evaluate(_clean_transition_clip(), make_context(), from_anchor=a, to_anchor=b)
    assert report.verdict is QCVerdict.PASS, explain(report)
    assert report.is_shippable
    assert report.repair_requests == ()
    assert not failures(report)


def test_a_blocking_spec_escalates_when_the_budget_is_gone():
    context = make_context(make_spec(occluder_kind=None), repairs_used=3)
    report = evaluate(synthetic_clip(), context)
    assert report.verdict is QCVerdict.ESCALATE
    assert not report.is_shippable
    assert has_reason(report, Reason.OCCLUDER_MISSING)


def test_a_blocking_spec_requests_a_repair_while_the_budget_lasts():
    report = evaluate(synthetic_clip(), make_context(make_spec(occluder_kind=None)))
    assert report.verdict is QCVerdict.REPAIR
    assert report.repair_requests
    assert report.repair_requests[0].startswith("dissolve.")


def test_a_frozen_clip_is_degrading_and_still_shippable():
    """AC-G-04's shape: a flawed clip that every alternative would have made worse."""
    context = make_context(repairs_used=3)
    report = evaluate(frozen_clip(30, frozen_from=12), context)
    assert report.verdict is QCVerdict.PASS
    assert report.is_shippable
    assert report.worst_severity is Severity.DEGRADING
    assert has_reason(report, Reason.FROZEN_SAMPLES)


def test_an_end_card_suppresses_freeze_and_motion():
    """AC-G-05. The end card's frozen tail is correct, not a defect."""
    spec = make_spec(role=ClipRole.END_CARD, from_photo="sky", to_photo="endcard")
    report = evaluate(frozen_clip(30, frozen_from=6), make_context(spec))
    freeze = find(report, MetricName.FREEZE)
    motion = find(report, MetricName.MEAN_MOTION)
    assert freeze is not None and freeze.suppressed
    assert motion is not None and motion.suppressed
    assert not has_reason(report, Reason.FROZEN_SAMPLES)


def test_a_vision_finding_blocks_and_never_auto_accepts():
    """The cheeseburger was never requested. Metric 9 escalates, never auto-accepts."""
    inspector = RecordedFrameInspector(
        findings=(
                vision_finding(3, 0.5, Reason.NON_KOSHER_CONTENT),
        )
    )
    context = make_context(repairs_used=3)  # budget exhausted
    report = evaluate(synthetic_clip(), context, inspector=inspector)
    assert report.verdict is QCVerdict.ESCALATE
    assert not report.is_shippable
    assert has_reason(report, Reason.NON_KOSHER_CONTENT)


def test_a_headless_defect_is_caught_from_sampled_frames():
    """AC-G-06. 19 frames out of ~190 -- invisible to a single-frame look."""
    inspector = RecordedFrameInspector(
        findings=tuple(
                vision_finding(i, i / 6, Reason.HEADLESS_PEOPLE)
                for i in range(8, 13)
            ),
    )
    report = evaluate(synthetic_clip(30), make_context(), inspector=inspector)
    safety = find(report, MetricName.OUTPUT_SAFETY)
    assert safety is not None
    assert reason_of(safety) is Reason.HEADLESS_PEOPLE
    assert safety.value == 5.0
    assert safety.value == 5.0


def test_text_is_only_read_when_text_is_expected():
    # No expected strings means no model call: metric 10 is suppressed, not defaulted.
    report = evaluate(synthetic_clip(), make_context(), inspector=CleanFrameInspector())
    text = find(report, MetricName.TEXT_INTEGRITY)
    assert text is not None and text.suppressed


def test_expected_text_that_is_absent_blocks():
    context = make_context(expected_texts=("SHANA TOVA",), repairs_used=3)
    report = evaluate(synthetic_clip(), context, inspector=CleanFrameInspector())
    assert has_reason(report, Reason.TEXT_MISMATCH)
    assert report.verdict is QCVerdict.ESCALATE


def test_a_join_is_measured_when_a_previous_frame_is_supplied():
    clip = synthetic_clip()
    report = evaluate(clip, make_context(), prev_last_frame=clip.first_frame + 1.0)
    join = find(report, MetricName.JOIN)
    assert join is not None and join.passed
    assert join.value == pytest.approx(1.0)


def test_an_unchained_join_is_degrading_but_shippable():
    """AC-M1-03b: clips 05-09 shipped with joins of 12+ while auto-repair was unproven."""
    clip = synthetic_clip()
    context = make_context(repairs_used=3)
    report = evaluate(clip, context, prev_last_frame=clip.first_frame + 13.0)
    assert has_reason(report, Reason.JOIN_TOO_HIGH)
    assert report.is_shippable
    assert report.verdict is QCVerdict.PASS


def test_the_report_narrows_to_contract_metrics():
    report = evaluate(synthetic_clip(), make_context())
    metrics = report.metrics
    assert len(metrics) == 11
    assert all(isinstance(m, QCMetric) for m in metrics)
    assert {m.name for m in metrics} == {m.value for m in MetricName}


def test_explain_returns_codes_not_prose():
    """S5 renders the plain language; this side of the boundary emits codes only."""
    report = evaluate(synthetic_clip(), make_context(make_spec(occluder_kind=None)))
    lines = explain(report)
    assert lines
    for line in lines:
        assert "=" in line
        # A reason code, never a sentence.
        assert not line.endswith(".")


def test_explain_is_empty_for_a_clean_report():
    report = QCReport(clip_id="c", verdict=QCVerdict.PASS)
    assert explain(report) == ()


def test_suppressed_reasons_lists_the_overrides_that_were_applied():
    spec = make_spec(role=ClipRole.END_CARD)
    report = evaluate(frozen_clip(20, frozen_from=4), make_context(spec))
    names = {name for name, _ in suppressed_reasons(report)}
    assert "freeze" in names
    assert "mean_motion" in names


def test_the_report_exposes_the_contact_sheet_path():
    report = evaluate(synthetic_clip(), make_context(), contact_sheet=Path("/tmp/sheet.png"))
    assert report.contact_sheet == "/tmp/sheet.png"


def test_an_object_lock_claim_is_checked_when_made():
    frames = np.full((24, 120, 200), 250.0, dtype=np.float32)
    for i in range(24):
        frames[i, 40:70, 60 + i * 3 : 90 + i * 3] = 20.0  # drifting, not locked
    context = make_context(lock_region=LockRegion(expected_span_s=2.0), repairs_used=3)
    report = evaluate(DecodedClip(frames=frames, fps=6.0), context)
    assert has_reason(report, Reason.OBJECT_LOCK_DRIFTED)
    # Visibly worse but shippable, which is how the reference film graded it.
    assert report.worst_severity is Severity.DEGRADING


def test_the_dead_hold_of_a_dark_occluder_is_reported_but_shippable():
    """clip_16b's trade-off: 0.67s of full black, accepted as degrading (AC-G-04)."""
    clip = synthetic_clip(30)
    frames = clip.frames.copy()
    frames[10:14] = 2.0
    spec = make_spec(brightness=BrightnessClass.DARK, occluder_kind=OccluderKind.CLOTH)
    context = make_context(spec, repairs_used=3)
    report = evaluate(DecodedClip(frames=frames, fps=6.0), context)
    dead = find(report, MetricName.DEAD_HOLD)
    assert dead is not None and not dead.passed
    assert dead.value == pytest.approx(4 / 6)
    assert report.is_shippable


def test_context_reports_its_own_state():
    context = make_context(repairs_used=1, max_repairs=3)
    assert context.repairs_remaining == 2
    assert not context.is_chained
    assert context.role is ClipRole.BODY


def test_context_knows_when_it_is_chained():
    context = make_context(prev_last_frame=Path("/tmp/prev.png"))
    assert context.is_chained


@requires_corpus
def test_evaluate_file_runs_end_to_end_on_a_real_clip(tmp_path: Path):
    from .conftest import ANCHORS, CORPUS

    spec = make_spec(
        from_photo="img15",
        to_photo="img125",
        occluder_kind=OccluderKind.MOTION_BLUR,
    )
    context = make_context(
        spec,
        from_anchor=ANCHORS / "img15_16x9.png",
        to_anchor=ANCHORS / "img125_16x9.png",
    )
    report = evaluate_file(next(CORPUS.glob("clip_17_*.mp4")), context)
    assert len(report.metrics) == 11
    assert report.is_shippable  # clip_17: zero dissolve, zero dead hold, zero frozen tail


# --- repairs_for: the S6 path back from a verdict to an applicable patch ------------
def test_repairs_for_recovers_the_full_requests_behind_the_rule_ids():
    """`QCReport.repair_requests` carries rule ids; S6 needs the patch to apply.

    Both must agree: the ids on the report are exactly the rules `repairs_for` yields, because
    they come from the same call. A drift here would have S10 promising one fix while S6
    applied another.
    """
    spec = make_spec(occluder_kind=None)
    report = evaluate(synthetic_clip(), make_context(spec))
    requests = repairs_for(report, spec)
    assert tuple(r.rule for r in requests) == report.repair_requests
    assert requests[0].spec_patch  # the part the id cannot carry


def test_repairs_for_returns_nothing_for_a_clean_report():
    a, b = _anchors()
    report = evaluate(_clean_transition_clip(), make_context(), from_anchor=a, to_anchor=b)
    assert repairs_for(report, make_spec()) == ()


def test_repairs_for_climbs_the_ladder_with_the_attempt():
    spec = make_spec()
    report = evaluate(frozen_clip(30, frozen_from=12), make_context(spec))
    first = repairs_for(report, spec, attempt=0)[0].rule
    second = repairs_for(report, spec, attempt=1)[0].rule
    assert first == "freeze.reduce_duration"
    assert second == "freeze.action_per_person"


def test_repairs_for_respects_the_cap():
    # The cap is the user's money: every attempt is billed.
    spec = make_spec()
    report = evaluate(frozen_clip(30, frozen_from=12), make_context(spec))
    assert repairs_for(report, spec, attempt=3, max_repairs=3) == ()


def test_the_report_lists_rule_ids_not_objects():
    """S9 prices the regenerate dialog and S10 renders it; neither should need QC's internals."""
    spec = make_spec(occluder_kind=None)
    report = evaluate(synthetic_clip(), make_context(spec))
    assert report.repair_requests
    assert all(isinstance(rule, str) for rule in report.repair_requests)
    assert all("." in rule for rule in report.repair_requests)
