"""Fakes and helpers for the contract's `FrameInspector` protocol.

The protocol itself now lives in `pfs_contracts.protocols`, along with `FrameSample` and
`FrameFinding`. What stays here is what QC needs to *use* it: two fakes, the frame sampler, and
the vocabulary of codes a vision inspector may legitimately report.

Metrics 1-8 and 11 are arithmetic. Metrics 9 (output safety) and 10 (text integrity) cannot be:
recognising a cheeseburger, a headless person or garbled Hebrew needs a model. QC consumes the
protocol and is built against these fakes (`docs/08 §1` rule 3), so it needs no API key and no
network.

Note the contract signature takes only `samples` -- no clip id. An inspector is therefore
per-clip or stateless, which is why `RecordedFrameInspector` holds one clip's recording rather
than a map. That is the better shape anyway: a fake that could be asked about the wrong clip
was a fake with a way to be wrong.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from pfs_contracts.domain import FrameFinding, FrameSample, Severity

from .types import Reason

#: Codes a vision inspector may legitimately report. Anything else is a protocol violation: a
#: metric that arithmetic can decide must not be decided by a model call.
VISION_REASONS: frozenset[Reason] = frozenset(
    {
        Reason.POLICY_CONTENT,
        Reason.NON_KOSHER_CONTENT,
        Reason.HEADLESS_PEOPLE,
        Reason.DEFORMED_PEOPLE,
        Reason.FABRICATED_SPEECH,
        Reason.UNSTATED_PHYSICS,
    }
)

#: `read_text` returns `FrameFinding`s rather than bare strings, so the recognised text needs a
#: field. It travels in `detail`, and `code` carries this marker. Pinned by the conformance
#: suite rather than left to each adapter's taste, because metric 10 compares `detail` against
#: the expected strings -- an adapter that put the text in `code` would silently read as empty
#: and every text check would pass.
TEXT_READ_CODE = "text_read"


def vision_finding(
    frame_index: int,
    timestamp_s: float,
    reason: Reason,
    *,
    detail: str = "",
    severity: Severity = Severity.BLOCKING,
) -> FrameFinding:
    """A contract `FrameFinding` carrying one of QC's vision reason codes."""
    return FrameFinding(
        frame_index=frame_index,
        timestamp_s=timestamp_s,
        code=reason.value,
        detail=detail,
        severity=severity,
    )


def text_finding(frame_index: int, timestamp_s: float, text: str) -> FrameFinding:
    """A contract `FrameFinding` carrying recognised text in `detail`."""
    return FrameFinding(
        frame_index=frame_index,
        timestamp_s=timestamp_s,
        code=TEXT_READ_CODE,
        detail=text,
        severity=Severity.COSMETIC,
    )


def recognised_text(findings: Sequence[FrameFinding]) -> tuple[str, ...]:
    """Pull the recognised strings out of a `read_text` result."""
    return tuple(f.detail for f in findings if f.detail)


class CleanFrameInspector:
    """Sees nothing wrong and reads no text.

    The default for clips with no text and no policy surface, and the baseline a real adapter
    must match on clean input.
    """

    id = "clean"

    def inspect(self, samples: Sequence[FrameSample]) -> tuple[FrameFinding, ...]:
        return ()

    def read_text(self, samples: Sequence[FrameSample]) -> tuple[FrameFinding, ...]:
        return ()


class RecordedFrameInspector:
    """Replays one clip's recorded observations.

    This is how the reference corpus's vision verdicts enter the test suite: the human who
    reviewed clip_14b recorded "cheeseburger", and that observation is data, not a measurement
    this engine can make.
    """

    id = "recorded"

    def __init__(
        self,
        findings: Sequence[FrameFinding] = (),
        texts: Sequence[FrameFinding] = (),
    ) -> None:
        for item in findings:
            if item.code not in {r.value for r in VISION_REASONS}:
                raise ValueError(f"{item.code} is not vision-detectable")
        self._findings = tuple(findings)
        self._texts = tuple(texts)

    def inspect(self, samples: Sequence[FrameSample]) -> tuple[FrameFinding, ...]:
        # Only report what the sampling actually reached. An inspector shown no frames must
        # report nothing -- anything else lets a sampling bug pass as a clean result, and sparse
        # sampling is exactly how the reference project lost a 0.8s defect. The contract states
        # this as a requirement, not a nicety.
        indices = {s.index for s in samples}
        return tuple(f for f in self._findings if f.frame_index in indices)

    def read_text(self, samples: Sequence[FrameSample]) -> tuple[FrameFinding, ...]:
        # No frames read means no text read. Returning the recording anyway would let metric 10
        # pass on a clip nobody looked at.
        if not samples:
            return ()
        return self._texts


def sample_indices(n_frames: int, *, stride: int = 1) -> list[int]:
    """Which frames to hand the inspector.

    Defaults to every decoded frame: at `fps=6` a 0.8s defect spans ~5 samples, and the
    reference project lost a headless-people defect precisely by looking at too few frames.
    """
    if stride < 1:
        raise ValueError("stride must be >= 1")
    return list(range(0, n_frames, stride))


def build_samples(frames: np.ndarray, *, fps: float, stride: int = 1) -> tuple[FrameSample, ...]:
    """Package decoded frames for an inspector."""
    return tuple(
        FrameSample(index=i, timestamp_s=i / fps if fps else 0.0, frame=frames[i])
        for i in sample_indices(int(frames.shape[0]), stride=stride)
    )
