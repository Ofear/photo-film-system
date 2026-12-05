"""PFS QC engine (S7).

The highest-value component and the cheapest: pure arithmetic over decoded frames, no ML, no
GPU, deterministic and fast. In the reference project a human ran these numbers by hand and
caught 12 rejects out of ~35 generations.

Two things to know before changing anything here:

1. **Never judge a clip on appearance.** Three defects were invisible to inspection of a
   single frame and all three shipped past a first look. A frozen tail looks *good* in a
   contact sheet.
2. **Never judge a vapour occluder by peak brightness.** A cloud interior peaks ~201 against
   cloth's 213 and that is correct. An engine that rejects correct work is worse than one
   that lets a flaw through. See `metrics/coverage.py`.
"""

from .contact_sheet import render_contact_sheet, render_contact_sheet_ffmpeg
from .decode import (
    DecodedClip,
    DecodeError,
    decode,
    decode_image,
    extract_first_frame,
    extract_last_frame,
    probe,
)
from .engine import evaluate, evaluate_file, explain, repairs_for, suppressed_reasons
from .inspector import (
    TEXT_READ_CODE,
    VISION_REASONS,
    CleanFrameInspector,
    RecordedFrameInspector,
    build_samples,
    recognised_text,
    text_finding,
    vision_finding,
)
from .ladder import LADDER, plan_repairs
from .severity import SEVERITY_BY_METRIC, decide_verdict, worst_of
from .types import (
    LockRegion,
    MetricName,
    QCContext,
    Reason,
    RepairRequest,
    failures,
    find,
    has_reason,
    metric,
    metric_name_of,
    reason_of,
    reasons_of,
    suppressed_metrics,
)

__all__ = [
    "LADDER",
    "SEVERITY_BY_METRIC",
    "TEXT_READ_CODE",
    "VISION_REASONS",
    "CleanFrameInspector",
    "DecodeError",
    "DecodedClip",
    "LockRegion",
    "MetricName",
    "QCContext",
    "Reason",
    "RecordedFrameInspector",
    "RepairRequest",
    "build_samples",
    "decide_verdict",
    "decode",
    "decode_image",
    "evaluate",
    "evaluate_file",
    "explain",
    "extract_first_frame",
    "extract_last_frame",
    "failures",
    "find",
    "has_reason",
    "metric",
    "metric_name_of",
    "plan_repairs",
    "probe",
    "reason_of",
    "reasons_of",
    "recognised_text",
    "render_contact_sheet",
    "render_contact_sheet_ffmpeg",
    "repairs_for",
    "suppressed_metrics",
    "suppressed_reasons",
    "text_finding",
    "vision_finding",
    "worst_of",
]
