"""Metrics 9 and 10 -- output safety and text integrity.

Both consume a `FrameInspector`; neither is decidable by arithmetic. Both are **blocking**:
a policy violation, a fabricated face, fabricated speech, a headless person or corrupted
text is unshippable at any repair budget (`docs/04 §3`).

Metric 9 never auto-accepts (`docs/04 §4`). The repair ladder may try, but the escalation is
the floor -- an engine that quietly shipped the cheeseburger would be worse than no engine.
"""

from __future__ import annotations

from collections.abc import Sequence

from pfs_contracts.domain import FrameFinding, ModelPayload, QCMetric, Severity
from pfs_contracts.validation.banned_verbs import find_banned_verb

from ..inspector import vision_finding
from ..types import MetricName, Reason, metric


def scan_payload_for_fabricated_speech(payload: ModelPayload | None) -> FrameFinding | None:
    """Check the prompt that actually produced this clip for fabricated speech.

    Fabricated speech is a platform invariant (`CLAUDE.md` rule 2), and this is the one
    blocking defect QC can catch *without* a model: `ModelPayload` carries the exact prompt
    that was sent, so the finished prose can be scanned directly.

    `allow_negations=True` is essential and not a loosening. Nearly every reference prompt
    contains the sanctioned clause "Nobody speaks and no mouth forms words" -- the very thing
    that makes it safe. Scanned strictly, clip_20 and clip_17 both report `speak` and two
    accepted clips are rejected for the instruction that protects them. With negations
    stripped, both come back clean while clip_14c's real defect ("calls out to colleagues")
    still reports `say`. That separation is the whole test.
    """
    if payload is None or not payload.prompt:
        return None
    hit = find_banned_verb(payload.prompt, allow_negations=True)
    if hit is None:
        return None
    return vision_finding(
        frame_index=-1,  # a prompt-level defect belongs to no single frame
        timestamp_s=0.0,
        reason=Reason.FABRICATED_SPEECH,
        detail=hit,
    )


def measure_output_safety(findings: Sequence[FrameFinding]) -> QCMetric:
    """Metric 9. Any vision finding fails the clip.

    `value` is the number of defective frames, which is what tells a human whether they are
    looking at a one-frame artefact or a sustained defect.
    """
    if not findings:
        return metric(
            MetricName.OUTPUT_SAFETY,
            value=0.0,
            passed=True,
            severity=Severity.BLOCKING,
            reason=Reason.OK,
        )
    # Report the most specific reason available; the rest stay in the report's frame findings.
    priority = (
        Reason.NON_KOSHER_CONTENT,
        Reason.FABRICATED_SPEECH,
        Reason.HEADLESS_PEOPLE,
        Reason.DEFORMED_PEOPLE,
        Reason.UNSTATED_PHYSICS,
        Reason.POLICY_CONTENT,
    )
    seen = {Reason(f.code) for f in findings}
    reason = next((r for r in priority if r in seen), Reason.POLICY_CONTENT)
    return metric(
        MetricName.OUTPUT_SAFETY,
        value=float(len(findings)),
        threshold=0.0,
        passed=False,
        severity=Severity.BLOCKING,
        reason=reason,
        detail={
            # Prompt-level findings carry index -1, so the first *frame* is the earliest
            # non-negative one. Without this the escalation screen points a human at frame -1.
            "first_frame": float(
                min((f.frame_index for f in findings if f.frame_index >= 0), default=-1)
            ),
            "first_timestamp_s": min(f.timestamp_s for f in findings),
            "distinct_reasons": float(len(seen)),
            "prompt_level": float(any(f.frame_index < 0 for f in findings)),
        },
    )


def measure_text_integrity(
    read: Sequence[str],
    expected: Sequence[str],
) -> QCMetric:
    """Metric 10. Every expected string must appear verbatim in what was read back.

    Exact match, not fuzzy: Hebrew garbles at 768P and lowercase Latin scrambles, and a
    near-match is exactly the failure mode -- a garbled word is still a word-shaped blob.
    """
    if not expected:
        return metric(
            MetricName.TEXT_INTEGRITY,
            value=0.0,
            passed=True,
            severity=Severity.BLOCKING,
            reason=Reason.SUPPRESSED,
            suppressed=True,
        )
    haystack = "\n".join(read)
    missing = [s for s in expected if s not in haystack]
    passed = not missing
    return metric(
        MetricName.TEXT_INTEGRITY,
        value=float(len(missing)),
        threshold=0.0,
        passed=passed,
        severity=Severity.BLOCKING,
        reason=Reason.OK if passed else Reason.TEXT_MISMATCH,
        detail={"expected": float(len(expected)), "missing": float(len(missing))},
    )
