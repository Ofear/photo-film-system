"""The QC engine: run all 11 metrics over one generation and return a verdict.

Cheap by design -- pure arithmetic over decoded frames, no GPU, deterministic. In the
reference project a human ran these numbers by hand and caught 12 rejects out of ~35
generations; that judgement is what this reproduces.

Order matters for one reason: the structural dissolve check costs nothing and runs before
any decode. Every repair attempt is billed to the user, so a defect detectable for free must
never wait for a full decode (`docs/04 §4`).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from pfs_contracts.domain import QCMetric, QCReport, QCVerdict, TransitionSpec
from pfs_contracts.protocols import FrameInspector

from .decode import (
    DecodedClip,
    decode,
    decode_image,
    extract_first_frame,
    extract_last_frame,
)
from .inspector import CleanFrameInspector, build_samples, recognised_text
from .ladder import NEVER_AUTO_ACCEPT, plan_repairs
from .metrics import (
    featureless_frame_mask,
    measure_brightness_drift,
    measure_coverage,
    measure_dead_hold,
    measure_dissolve,
    measure_freeze,
    measure_join,
    measure_landing,
    measure_mean_motion,
    measure_object_lock,
    measure_output_safety,
    measure_text_integrity,
    scan_payload_for_fabricated_speech,
)
from .severity import decide_verdict
from .types import (
    MetricName,
    QCContext,
    Reason,
    RepairRequest,
    failures,
    reason_of,
    suppressed_metrics,
)


def evaluate(
    clip: DecodedClip,
    context: QCContext,
    *,
    inspector: FrameInspector | None = None,
    prev_last_frame: np.ndarray | None = None,
    first_frame: np.ndarray | None = None,
    from_anchor: np.ndarray | None = None,
    to_anchor: np.ndarray | None = None,
    target_anchor: np.ndarray | None = None,
    contact_sheet: Path | None = None,
) -> QCReport:
    """Measure a decoded clip and return its report.

    Arrays are passed in rather than read from `context` so this stays a pure function over
    frames: the fixture suite drives it with real anchors, and unit tests drive it with
    synthetic ones, through the same path.

    `first_frame` overrides the frame the join is measured against. Supply the clip's *true*
    first frame -- `extract_first_frame` -- because the decode's resampled frame 0 is not the
    frame a viewer sees at the cut, and the difference is large enough to flip a join verdict.
    """
    inspector = inspector or CleanFrameInspector()
    spec = context.transition
    role = context.role
    join_frame = clip.first_frame if first_frame is None else first_frame
    # A fully-covering occluder is featureless at any brightness, so the freeze metric must
    # not count it; metric 11 applies the stricter extreme-luma test for itself.
    occluded = featureless_frame_mask(clip.spatial_std)

    samples = build_samples(clip.frames, fps=clip.fps)
    # The prompt scan is free and runs first: fabricated speech is decidable from the words
    # that were sent, with no model call and no dependence on what the sampler happened to see.
    prompt_findings = scan_payload_for_fabricated_speech(context.payload)
    frame_findings = tuple(inspector.inspect(samples))
    if prompt_findings is not None:
        frame_findings = (prompt_findings, *frame_findings)
    texts = recognised_text(inspector.read_text(samples)) if context.expected_texts else ()

    metrics: tuple[QCMetric, ...] = (
        measure_join(prev_last_frame, join_frame, role=role),
        measure_brightness_drift(prev_last_frame, join_frame, role=role),
        measure_freeze(clip.diffs, fps=clip.fps, role=role, occluded_frames=occluded),
        measure_mean_motion(clip.diffs, role=role),
        measure_dissolve(
            clip.frames, spec=spec, from_anchor=from_anchor, to_anchor=to_anchor
        ),
        measure_coverage(clip.frames, clip.luma, spec=spec),
        measure_object_lock(clip.frames, fps=clip.fps, region=context.lock_region),
        measure_landing(clip.last_frame, target_anchor),
        measure_output_safety(frame_findings),
        measure_text_integrity(texts, context.expected_texts),
        measure_dead_hold(
            clip.luma,
            clip.spatial_std,
            fps=clip.fps,
            deliberate_cut_to_black=context.deliberate_cut_to_black,
        ),
    )

    repairs = plan_repairs(
        metrics, spec, attempt=context.repairs_used, max_repairs=context.max_repairs
    )
    active_reasons = {reason_of(m) for m in metrics if not m.passed and not m.suppressed}
    verdict = decide_verdict(
        metrics,
        repairs_remaining=context.repairs_remaining,
        repair_available=bool(repairs),
    )
    # Safety and person-integrity defects never auto-accept, whatever the budget says.
    if verdict is QCVerdict.PASS and (active_reasons & NEVER_AUTO_ACCEPT):
        verdict = QCVerdict.ESCALATE

    return QCReport(
        clip_id=context.clip_id,
        verdict=verdict,
        metrics=metrics,
        # The contract carries repair *rule ids*; S6 gets the patches from `repairs_for`.
        repair_requests=tuple(r.rule for r in repairs),
        contact_sheet=str(contact_sheet) if contact_sheet is not None else None,
    )


def repairs_for(
    report: QCReport,
    spec: TransitionSpec,
    *,
    attempt: int = 0,
    max_repairs: int = 3,
) -> tuple[RepairRequest, ...]:
    """The full repair requests behind `report.repair_requests`.

    `QCReport.repair_requests` carries rule ids, which is the right shape for a verdict: S9 and
    S10 only need to say what will be tried. S6 actually applies the change, so it needs the
    structural patch and the directives -- and gets them here, from the report it already holds.

    Recomputed rather than stashed on the side, so there is exactly one definition of what a
    given verdict asks for and no second copy to drift.
    """
    return plan_repairs(
        report.metrics, spec, attempt=attempt, max_repairs=max_repairs
    )


def evaluate_file(
    video: Path,
    context: QCContext,
    *,
    inspector: FrameInspector | None = None,
    contact_sheet: Path | None = None,
) -> QCReport:
    """Decode `video` and evaluate it, resolving anchors from the context's paths.

    A missing anchor is not an error: metrics that cannot be measured are suppressed rather
    than failed, because a suppressed metric is honest and a defaulted one is a lie.
    """
    clip = decode(video)
    prev_last = (
        extract_last_frame(context.prev_last_frame)
        if context.prev_last_frame is not None and context.prev_last_frame.suffix == ".mp4"
        else (
            decode_image(context.prev_last_frame) if context.prev_last_frame is not None else None
        )
    )
    report = evaluate(
        clip,
        context,
        inspector=inspector,
        prev_last_frame=prev_last,
        first_frame=extract_first_frame(video),
        from_anchor=decode_image(context.from_anchor) if context.from_anchor else None,
        to_anchor=decode_image(context.to_anchor) if context.to_anchor else None,
        target_anchor=decode_image(context.target_anchor) if context.target_anchor else None,
        contact_sheet=contact_sheet,
    )
    return report


def explain(report: QCReport) -> tuple[str, ...]:
    """Machine-readable failure summary for the escalation path.

    Deliberately terse `metric=reason value/threshold` triples, **not** prose. The plain
    language a user reads ("the last 2.7 seconds are frozen") is rendered by S5 from these
    reason codes; if this function ever returned a sentence destined for a video model, the
    boundary would have leaked.
    """
    out = []
    for m in failures(report):
        threshold = "-" if m.threshold is None else f"{m.threshold:g}"
        out.append(f"{m.name}={m.reason} {m.value:.3g}/{threshold}")
    return tuple(out)


def suppressed_reasons(report: QCReport) -> tuple[tuple[MetricName, Reason], ...]:
    """Which metrics a context override switched off, so an operator can see the overrides
    that were applied rather than guessing why a metric is absent.

    `QCReport.reasons` deliberately excludes suppressed metrics -- otherwise "end_card" lands on
    the escalation screen as though the intentional frozen tail were a defect. This is the other
    half of that: the overrides, reported as overrides.
    """
    return tuple(
        (MetricName(m.name), reason_of(m)) for m in suppressed_metrics(report)
    )
