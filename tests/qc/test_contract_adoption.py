"""Adoption of the contract types added after S7 started.

Three arrived: `domain.errors`, `ModelPayload`, and `find_banned_verb`. Two have a real site
in QC and are used; one does not, and saying so is more useful than inventing a use.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts.domain import GenMode, ModelPayload, QCMetric, QCReport, QCVerdict, Severity
from pfs_contracts.domain.errors import BalanceExhausted, DownloadStalled
from pfs_qc import MetricName, decode, evaluate
from pfs_qc.decode import DecodeError, _looks_truncated
from pfs_qc.metrics import scan_payload_for_fabricated_speech
from pfs_qc.types import Reason, find, reason_of

from .conftest import make_context, requires_corpus, synthetic_clip

#: The sanctioned no-speech clause that appears in nearly every reference prompt. It is what
#: makes a prompt safe, so a strict scan reporting it as a violation gets things exactly
#: backwards.
NO_SPEECH = "Nobody speaks and no mouth forms words."


def safety_of(report):
    """Metric 9 from a report, asserted present."""
    found = find(report, MetricName.OUTPUT_SAFETY)
    assert found is not None
    return found


def payload(prompt: str) -> ModelPayload:
    return ModelPayload(
        model_id="minimax-h3",
        mode=GenMode.KEYFRAME,
        prompt=prompt,
        body={"prompt": prompt},
        resolution="2560x1440",
        duration_s=6,
    )


# --- find_banned_verb: fabricated speech from the prompt that produced the clip -----
def test_the_sanctioned_no_speech_clause_is_not_a_violation():
    """The clause that protects the clip must not condemn it.

    Scanned strictly, the reference prompts for clip_20 and clip_17 both report `speak` --
    two accepted clips rejected for their own safety instruction.
    """
    prompt = f"A hand sweeps a white coat across the lens. {NO_SPEECH}"
    assert scan_payload_for_fabricated_speech(payload(prompt)) is None


def test_real_fabricated_speech_is_caught_even_beside_the_clause():
    """clip_14c's defect: "calls out to colleagues", alongside the no-speech clause.

    This is the separation that matters -- the negation strip must not become a blanket
    amnesty for the rest of the prompt.
    """
    prompt = f"{NO_SPEECH} He calls out to colleagues across the room."
    finding = scan_payload_for_fabricated_speech(payload(prompt))
    assert finding is not None
    assert finding.code == Reason.FABRICATED_SPEECH.value
    assert finding.frame_index == -1  # a prompt-level defect belongs to no single frame


def test_no_payload_means_no_prompt_scan():
    assert scan_payload_for_fabricated_speech(None) is None


def test_an_empty_prompt_is_not_scanned():
    assert scan_payload_for_fabricated_speech(payload("")) is None


def test_fabricated_speech_in_the_prompt_blocks_the_clip():
    """Metric 9 without a model call. Fabricated speech is a platform invariant."""
    context = make_context(
        payload=payload("He shouts to the others. Camera pushes in."), repairs_used=3
    )
    report = evaluate(synthetic_clip(), context)
    safety = find(report, MetricName.OUTPUT_SAFETY)
    assert safety is not None
    assert not safety.passed
    assert reason_of(safety) is Reason.FABRICATED_SPEECH
    assert safety.detail["prompt_level"] == 1.0
    assert not report.is_shippable
    assert report.verdict is QCVerdict.ESCALATE  # never auto-accept


def test_a_clean_prompt_leaves_metric_9_silent():
    context = make_context(payload=payload(f"She raises her cup. {NO_SPEECH}"))
    report = evaluate(synthetic_clip(), context)
    safety = find(report, MetricName.OUTPUT_SAFETY)
    assert safety is not None and safety.passed


def test_a_prompt_defect_and_a_frame_defect_both_survive():
    """A prompt-level finding must not displace what the inspector saw."""
    from pfs_qc import RecordedFrameInspector
    from pfs_qc.inspector import vision_finding

    inspector = RecordedFrameInspector(
        findings=(vision_finding(4, 0.67, Reason.NON_KOSHER_CONTENT),)
    )
    context = make_context(payload=payload("He answers her question."), repairs_used=3)
    report = evaluate(synthetic_clip(), context, inspector=inspector)
    # Both defects reach metric 9: two distinct reasons, and the prompt-level flag set.
    assert safety_of(report).detail["distinct_reasons"] == 2.0
    assert safety_of(report).detail["prompt_level"] == 1.0
    # The escalation screen points at the earliest real frame, not at index -1.
    assert safety_of(report).detail["first_frame"] == 4.0


# --- ModelPayload: joining a verdict back to the prompt that caused it --------------
def test_the_payload_supplies_its_own_digest_so_qc_does_not_echo_it():
    """What makes the ladder learnable (`docs/07 §5`) is joining a verdict to exact wording.

    QC does **not** restate the digest on the report. Whoever holds the payload can compute
    `prompt_sha256` themselves, and a second copy is a second thing to keep in sync. The
    contract `QCReport` has no such field, and it does not need one.
    """
    p = payload(f"A cloth sweeps across the lens. {NO_SPEECH}")
    assert len(p.prompt_sha256) == 64
    assert p.prompt_sha256 != payload("something else").prompt_sha256
    report = evaluate(synthetic_clip(), make_context(payload=p))
    assert not hasattr(report, "prompt_sha256")


# --- DownloadStalled: resume the fetch, never resubmit the generation ---------------
def test_a_truncated_download_raises_download_stalled(tmp_path: Path):
    """**This distinction is worth money.**

    A partially-fetched MP4 has no `moov` atom and fails to open exactly like a corrupt one,
    but the right responses are opposites: resume the fetch, or abandon the clip. Reporting a
    stalled download as a decode failure invites a regeneration, which pays the vendor twice
    for a clip that already exists server-side.
    """
    partial = tmp_path / "clip.mp4"
    # The reference failure froze at exactly this size.
    partial.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * (262144 - 8))
    with pytest.raises(DownloadStalled, match="resume the download"):
        decode(partial)


def test_download_stalled_is_a_timeout_so_existing_handlers_catch_it():
    # It subclasses TimeoutError, so a retry/backoff handler catches it without knowing QC.
    assert issubclass(DownloadStalled, TimeoutError)


def test_a_missing_file_is_a_decode_error_not_a_stall(tmp_path: Path):
    # Nothing to resume: this is not a stalled fetch.
    with pytest.raises(DecodeError, match="no such file"):
        decode(tmp_path / "absent.mp4")


def test_an_empty_file_is_not_treated_as_a_stall(tmp_path: Path):
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(DecodeError):
        decode(empty)


def test_looks_truncated_needs_both_a_nonempty_file_and_a_container_error(tmp_path: Path):
    present = tmp_path / "x.mp4"
    present.write_bytes(b"abc")
    assert _looks_truncated(present, "moov atom not found")
    assert not _looks_truncated(present, "No such filter 'bogus'")
    assert not _looks_truncated(tmp_path / "gone.mp4", "moov atom not found")


@requires_corpus
def test_a_complete_corpus_clip_does_not_raise(tmp_path: Path):
    from .conftest import CORPUS

    clip = decode(next(CORPUS.glob("clip_17_*.mp4")))
    assert clip.n_frames > 10


# --- BalanceExhausted: no site in QC, and that is the correct answer ----------------
def test_balance_exhausted_has_no_site_in_this_engine():
    """QC measures; it does not spend.

    `BalanceExhausted` is raised where money moves -- S5's adapter on a 402, handled by S6
    pausing the job. QC's only relationship to the budget is the repair cap, and the cap is
    enforced by *returning no repairs*, not by raising: `plan_repairs` at the cap yields `()`
    so the caller decides between accepting a degrading clip and escalating. Raising here
    would turn a normal end-of-ladder into an exception path.

    Asserted rather than merely stated so the claim stays true if someone adds a raise.
    """
    import pfs_qc
    from pfs_qc import ladder, severity
    from pfs_qc.thresholds import MAX_REPAIRS_PER_CLIP

    for module in (pfs_qc, ladder, severity):
        source = Path(module.__file__ or "").read_text()
        assert "BalanceExhausted" not in source

    from pfs_contracts.domain import Severity
    from pfs_qc.types import metric

    finding = metric(
        MetricName.FREEZE,
        value=9.0,
        passed=False,
        severity=Severity.DEGRADING,
        reason=Reason.FROZEN_SAMPLES,
    )
    from .conftest import make_spec

    assert ladder.plan_repairs([finding], make_spec(), attempt=MAX_REPAIRS_PER_CLIP) == ()
    assert BalanceExhausted.__module__ == "pfs_contracts.domain.errors"


# --- Reason codes survive as open contract strings (S1's task 4) --------------------
def test_reason_enums_survive_as_contract_strings():
    """`QCMetric.reason` is typed `str`, not an enum, so QC can add a reason code without a
    contract change. Verified end to end rather than assumed.

    `metric()` writes `.value` explicitly, so the stored field is a plain `str` whatever
    pydantic decides to do with a `StrEnum` -- and `reason_of` reconstructs the enum.
    """
    from pfs_qc.types import metric, reason_of

    m = metric(
        MetricName.DEAD_HOLD,
        0.67,
        threshold=0.25,
        passed=False,
        severity=Severity.DEGRADING,
        reason=Reason.DEAD_HOLD_TOO_LONG,
    )
    assert type(m.reason) is str
    assert m.reason == "dead_hold_too_long"
    assert reason_of(m) is Reason.DEAD_HOLD_TOO_LONG
    assert m.name == "dead_hold"


def test_reason_codes_survive_a_json_round_trip():
    """The reason has to cross a process boundary intact: S6 reads it from a queue payload and
    S10 renders it in a browser."""
    from pfs_qc.types import metric, reason_of

    report = QCReport(
        clip_id="c",
        verdict=QCVerdict.PASS,
        metrics=(
            metric(
                MetricName.FREEZE,
                16.0,
                passed=False,
                severity=Severity.DEGRADING,
                reason=Reason.FROZEN_SAMPLES,
            ),
        ),
    )
    restored = QCReport.model_validate_json(report.model_dump_json())
    assert restored.reasons == ("frozen_samples",)
    assert reason_of(restored.metrics[0]) is Reason.FROZEN_SAMPLES


def test_every_reason_code_round_trips():
    for reason in Reason:
        assert Reason(reason.value) is reason


def test_an_unrecognised_reason_code_raises_rather_than_defaulting():
    """The cost of an open `str`, accepted deliberately.

    A code QC does not know means the ladder has no rung for it, so `reason_of` raises instead
    of mapping it to `OK`. Defaulting would turn another section's unknown failure into a pass,
    which is the one outcome worse than an exception.

    S7 does **not** want the field closed to an enum: an open string is what lets QC add
    `coverage_no_build` without a contract change, and QC is the only writer.
    """
    from pfs_qc.types import reason_of

    foreign = QCMetric(name="join", value=9.0, passed=False, reason="code_from_another_section")
    with pytest.raises(ValueError, match="not a valid Reason"):
        reason_of(foreign)


def test_the_contract_report_excludes_suppressed_metrics_from_reasons():
    """S1's design decision, verified from QC's side.

    An end card's suppressed freeze metric must not appear in `reasons` -- otherwise the
    escalation screen shows the intentional frozen tail as a defect (AC-G-05).
    """
    from pfs_qc.types import metric

    report = QCReport(
        clip_id="c",
        verdict=QCVerdict.PASS,
        metrics=(
            metric(
                MetricName.FREEZE,
                6.0,
                passed=True,
                severity=Severity.DEGRADING,
                reason=Reason.SUPPRESSED,
                suppressed=True,
            ),
        ),
    )
    assert report.reasons == ()
    assert report.is_shippable
    assert report.worst_severity is Severity.COSMETIC
