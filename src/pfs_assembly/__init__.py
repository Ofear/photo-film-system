"""S8 — assembly and delivery.

Shared-frame trim, concat, ambience normalization, music bed + ducking, encode ladder,
thumbnails, editor-project export.

The two things to know before using this package:

1. **Every subprocess goes through `ffmpeg.run()`**, which resolves the binary with
   `imageio_ffmpeg.get_ffmpeg_exe()`. Never call bare `ffmpeg`: the system build on the
   reference machine is 4.3 with no working H.264 encoder, and assembly must re-encode because
   `-c copy` cannot trim these single-keyframe generations. See `ffmpeg.py`'s docstring.
2. **The cut points are decided in `timeline.py`, which touches no files.** The encoder renders
   a `Timeline`; it never invents one. That is what makes the film's cuts comparable with the
   hand-assembled `Dairyco-2026.kdenlive` without encoding anything.

The frozen `Encoder` protocol (`concat`, `ladder`, `extract_last_frame`, `extract_first_frame`)
is satisfied by both `FFmpegEncoder` and `FakeEncoder`, and both pass `conformance.run_all`.
"""

from __future__ import annotations

from .audio import (
    AmbiencePlan,
    LoudnessStats,
    measure_loudness,
    measure_timeline_ambience,
    plan_ambience,
)
from .conformance import check_behaviour, check_protocol, run_all
from .delivery import Delivery, deliver
from .encoder import AssemblyResult, EncodeProfile, FFmpegEncoder
from .fake import FakeEncoder
from .ffmpeg import (
    FFmpegError,
    FFmpegUnavailable,
    MediaInfo,
    count_frames,
    ffmpeg_available,
    ffmpeg_exe,
    ffmpeg_version,
    has_encoder,
    probe,
)
from .frames import extract_first_frame, extract_frame_at, extract_last_frame
from .kdenlive import ProjectRead, read_project, write_project
from .ladder import LADDER, Rung, encode_ladder, rungs_for
from .measure import (
    CutComparison,
    FilmMeasurement,
    PlacedCut,
    PlacementCheck,
    Stall,
    TrimDecision,
    brightness_drift,
    compare_cuts,
    decide_shared_trim,
    decode_frames_at,
    decode_grey,
    detect_cuts,
    frame_diffs,
    join_pair_diffs,
    join_score,
    join_stalls,
    measure_film,
    stalls_at,
    verify_placement,
)
from .repair import JoinRepair, estimate_join_repair, repair_filter
from .thumbnails import Thumbnails, contact_sheet, make_thumbnails, poster_frame
from .timeline import (
    DEFAULT_FPS,
    ClipInput,
    Item,
    MusicBed,
    Timeline,
    TimelineError,
    describe,
    plan_timeline,
    timeline_from_cuts,
)

__all__ = [
    "DEFAULT_FPS",
    "LADDER",
    "AmbiencePlan",
    "AssemblyResult",
    "ClipInput",
    "CutComparison",
    "Delivery",
    "EncodeProfile",
    "FFmpegEncoder",
    "FFmpegError",
    "FFmpegUnavailable",
    "FakeEncoder",
    "FilmMeasurement",
    "Item",
    "JoinRepair",
    "LoudnessStats",
    "MediaInfo",
    "MusicBed",
    "PlacedCut",
    "PlacementCheck",
    "ProjectRead",
    "Rung",
    "Stall",
    "Thumbnails",
    "Timeline",
    "TimelineError",
    "TrimDecision",
    "brightness_drift",
    "check_behaviour",
    "check_protocol",
    "compare_cuts",
    "contact_sheet",
    "count_frames",
    "decide_shared_trim",
    "decode_frames_at",
    "decode_grey",
    "deliver",
    "describe",
    "detect_cuts",
    "encode_ladder",
    "estimate_join_repair",
    "extract_first_frame",
    "extract_frame_at",
    "extract_last_frame",
    "ffmpeg_available",
    "ffmpeg_exe",
    "ffmpeg_version",
    "frame_diffs",
    "has_encoder",
    "join_pair_diffs",
    "join_score",
    "join_stalls",
    "make_thumbnails",
    "measure_film",
    "measure_loudness",
    "measure_timeline_ambience",
    "plan_ambience",
    "plan_timeline",
    "poster_frame",
    "probe",
    "read_project",
    "repair_filter",
    "run_all",
    "rungs_for",
    "stalls_at",
    "timeline_from_cuts",
    "verify_placement",
    "write_project",
]
