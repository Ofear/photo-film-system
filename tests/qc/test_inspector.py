"""The contract's `FrameInspector` protocol, QC's fakes, and the conformance suite both pass.

`docs/08 §1` rule 3: every protocol ships a fake and a conformance suite, and the real
implementation passes the *same* suite as the fake. A fake that is easier than reality is a lie
nine sections inherit -- so `check_frame_inspector` is written to run unchanged against a live
vision adapter.

It has already earned its keep twice: it caught a fake returning recorded findings for an empty
sample list (which the contract now states as a requirement, because a fake reporting CLEAN on a
clip nobody looked at is the worst possible failure for a safety metric -- it is invisible), and
it caught the same bug again in `read_text`.
"""

from __future__ import annotations

import numpy as np
import pytest

from pfs_contracts.domain import FrameSample, Severity
from pfs_contracts.protocols import FrameInspector
from pfs_qc import CleanFrameInspector, RecordedFrameInspector
from pfs_qc.inspector import (
    TEXT_READ_CODE,
    VISION_REASONS,
    build_samples,
    recognised_text,
    sample_indices,
    text_finding,
    vision_finding,
)
from pfs_qc.types import Reason

from .conftest import synthetic_clip


def check_frame_inspector(inspector: FrameInspector) -> None:
    """Conformance suite for any `FrameInspector`, fake or real.

    Asserts the contract, never a particular verdict: an inspector may see anything in a frame,
    but it must report only indices it was given, stay inside the vision-detectable code set,
    return nothing for an empty sample list, and carry recognised text in `detail`.
    """
    assert isinstance(inspector, FrameInspector)
    assert isinstance(inspector.id, str) and inspector.id

    # An inspector shown no frames has seen nothing. Required by the contract.
    assert tuple(inspector.inspect(())) == ()
    assert tuple(inspector.read_text(())) == ()

    clip = synthetic_clip(12)
    samples = build_samples(clip.frames, fps=clip.fps)
    indices = {s.index for s in samples}

    for finding in inspector.inspect(samples):
        assert finding.code in {r.value for r in VISION_REASONS}, (
            f"{finding.code} is not vision-detectable"
        )
        assert finding.frame_index in indices, "reported a frame it was not shown"
        assert finding.timestamp_s >= 0.0

    for finding in inspector.read_text(samples):
        # Pinned by this suite rather than left to each adapter's taste: metric 10 compares
        # `detail` against the expected strings, so an adapter putting the text in `code`
        # would read as empty and every text check would silently pass.
        assert finding.code == TEXT_READ_CODE
        assert isinstance(finding.detail, str)
        assert finding.frame_index in indices


def test_the_clean_inspector_conforms():
    check_frame_inspector(CleanFrameInspector())


def test_the_recorded_inspector_conforms_when_empty():
    check_frame_inspector(RecordedFrameInspector())


def test_the_recorded_inspector_conforms_when_it_has_findings():
    check_frame_inspector(
        RecordedFrameInspector(
            findings=(vision_finding(4, 0.67, Reason.NON_KOSHER_CONTENT),),
            texts=(text_finding(4, 0.67, "SHANA TOVA"),),
        )
    )


def test_the_clean_inspector_sees_nothing():
    clip = synthetic_clip(10)
    samples = build_samples(clip.frames, fps=clip.fps)
    assert CleanFrameInspector().inspect(samples) == ()
    assert CleanFrameInspector().read_text(samples) == ()


def test_the_recorded_inspector_replays_what_the_sampler_reached():
    inspector = RecordedFrameInspector(findings=(vision_finding(0, 0.0, Reason.POLICY_CONTENT),))
    clip = synthetic_clip(5)
    assert len(inspector.inspect(build_samples(clip.frames, fps=clip.fps))) == 1


def test_the_recorded_inspector_hides_a_defect_the_sampler_skipped():
    """A defect outside the sampled frames must not be reported.

    Reporting it anyway would hide a sampling bug -- and the reference project lost a 0.8s
    headless-people defect precisely by sampling too sparsely.
    """
    inspector = RecordedFrameInspector(
        findings=(vision_finding(99, 16.5, Reason.HEADLESS_PEOPLE),)
    )
    clip = synthetic_clip(10)
    assert inspector.inspect(build_samples(clip.frames, fps=clip.fps)) == ()


def test_the_recorded_inspector_reports_nothing_for_no_samples():
    """The bug the conformance suite caught. A safety metric reporting clean on a clip nobody
    looked at fails invisibly, which is why the contract makes this a requirement."""
    inspector = RecordedFrameInspector(
        findings=(vision_finding(0, 0.0, Reason.NON_KOSHER_CONTENT),),
        texts=(text_finding(0, 0.0, "SHANA TOVA"),),
    )
    assert inspector.inspect(()) == ()
    assert inspector.read_text(()) == ()


def test_the_recorded_inspector_rejects_a_code_a_model_cannot_see():
    # A metric arithmetic can decide must not be decided by a model call.
    with pytest.raises(ValueError, match="not vision-detectable"):
        RecordedFrameInspector(findings=(vision_finding(0, 0.0, Reason.JOIN_TOO_HIGH),))


def test_vision_findings_default_to_blocking():
    finding = vision_finding(2, 0.33, Reason.HEADLESS_PEOPLE)
    assert finding.severity is Severity.BLOCKING
    assert finding.code == Reason.HEADLESS_PEOPLE.value


def test_text_findings_carry_the_text_in_detail():
    finding = text_finding(3, 0.5, "SHANA TOVA")
    assert finding.code == TEXT_READ_CODE
    assert finding.detail == "SHANA TOVA"


def test_recognised_text_extracts_the_strings():
    findings = (text_finding(1, 0.16, "SHANA"), text_finding(2, 0.33, "TOVA"))
    assert recognised_text(findings) == ("SHANA", "TOVA")


def test_recognised_text_skips_empty_reads():
    assert recognised_text((text_finding(1, 0.16, ""),)) == ()


def test_sample_indices_covers_every_frame_by_default():
    # At fps=6 a 0.8s defect spans ~5 samples; sparser sampling is how one was missed.
    assert sample_indices(5) == [0, 1, 2, 3, 4]


def test_sample_indices_honours_a_stride():
    assert sample_indices(10, stride=3) == [0, 3, 6, 9]


def test_sample_indices_rejects_a_zero_stride():
    with pytest.raises(ValueError, match="stride must be"):
        sample_indices(10, stride=0)


def test_build_samples_carries_timestamps_and_pixels():
    clip = synthetic_clip(4)
    samples = build_samples(clip.frames, fps=6.0)
    assert [s.timestamp_s for s in samples] == pytest.approx([0.0, 1 / 6, 2 / 6, 3 / 6])
    assert isinstance(samples[0], FrameSample)
    # `frame` is typed Any in the contract so contracts stay free of numpy; the array survives.
    assert isinstance(samples[0].frame, np.ndarray)


def test_every_vision_reason_is_a_real_reason_code():
    assert set(Reason) >= VISION_REASONS
