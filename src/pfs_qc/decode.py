"""Decode once, measure many times.

`docs/04 §6`: decode once per generation at `fps=6` for motion work, plus first/last frames
and 8 stills for the contact sheet. Everything downstream is a pure function over the
arrays this module produces, which is what makes the metrics deterministic and testable
without a video file.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np

from pfs_contracts.domain.errors import DownloadStalled

from .thresholds import ANALYSIS_FPS, ANALYSIS_HEIGHT, ANALYSIS_WIDTH


class DecodeError(RuntimeError):
    """Raised when ffmpeg cannot produce usable frames from a *complete* file."""


def _looks_truncated(path: Path, stderr: str) -> bool:
    """Whether a file that failed to open looks like an incomplete download.

    A partially-fetched MP4 has no `moov` atom, because the container index is written last.
    That is the signature of the reference failure: an un-timed-out fetch frozen forever at
    exactly 262144 bytes while the generation had already succeeded server-side.
    """
    if not path.exists() or path.stat().st_size == 0:
        return False
    markers = ("moov atom not found", "Invalid data found when processing input")
    return any(m in stderr for m in markers)


def ffmpeg_available() -> bool:
    """True when both ffmpeg and ffprobe are on PATH."""
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


@dataclass(frozen=True)
class DecodedClip:
    """Greyscale frames at the analysis basis, plus the derived series every metric shares.

    Construct directly from an array in unit tests; use `decode()` for a real file.
    """

    #: (N, H, W) float32 greyscale frames at ANALYSIS_FPS.
    frames: np.ndarray
    fps: float = float(ANALYSIS_FPS)
    #: Native dimensions of the source, recorded for the report.
    source_width: int = 0
    source_height: int = 0
    duration_s: float = 0.0
    path: Path | None = None

    def __post_init__(self) -> None:
        if self.frames.ndim != 3 or self.frames.shape[0] < 1:
            raise DecodeError(f"expected (N,H,W) with N>=1, got {self.frames.shape}")

    @property
    def n_frames(self) -> int:
        return int(self.frames.shape[0])

    @cached_property
    def luma(self) -> np.ndarray:
        """Per-frame mean luma."""
        return self.frames.mean(axis=(1, 2))

    @cached_property
    def spatial_std(self) -> np.ndarray:
        """Per-frame spatial standard deviation. Near zero means a featureless frame."""
        return self.frames.std(axis=(1, 2))

    @cached_property
    def diffs(self) -> np.ndarray:
        """Mean absolute difference between consecutive frames: the motion series."""
        if self.n_frames < 2:
            return np.zeros(0, dtype=np.float32)
        return np.abs(np.diff(self.frames, axis=0)).mean(axis=(1, 2))

    @property
    def first_frame(self) -> np.ndarray:
        return self.frames[0]

    @property
    def last_frame(self) -> np.ndarray:
        return self.frames[-1]

    def still_indices(self, count: int = 8) -> list[int]:
        """Evenly spaced frame indices spanning the whole clip, for the contact sheet."""
        if count < 1:
            raise ValueError("count must be >= 1")
        if self.n_frames <= count:
            return list(range(self.n_frames))
        return [round(i * (self.n_frames - 1) / (count - 1)) for i in range(count)]

    def seconds_for_samples(self, count: int) -> float:
        """How many seconds `count` motion samples represent."""
        return count / self.fps


def _run(args: list[str], *, source: Path | None = None) -> bytes:
    """Run ffmpeg/ffprobe, distinguishing a bad video from an incomplete one.

    The distinction is worth money. A truncated download and a corrupt generation both fail
    to decode, but the correct responses are opposites: resume the fetch, or give up on the
    clip. Reporting a stalled download as a decode failure invites the orchestrator to
    regenerate, which pays the vendor twice for one clip -- and the video already exists
    server-side (`DownloadStalled`, `docs/06 §5.2` full pass-through).
    """
    proc = subprocess.run(args, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace")
        if source is not None and _looks_truncated(source, stderr):
            raise DownloadStalled(
                f"{source} looks incompletely fetched ({source.stat().st_size} bytes); "
                "resume the download rather than regenerating"
            )
        raise DecodeError(f"{args[0]} failed: {stderr[:400]}")
    return proc.stdout


def probe(path: Path) -> dict[str, float]:
    """Native width, height and duration of a video's first video stream."""
    raw = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,duration",
            "-of",
            "json",
            str(path),
        ],
        source=path,
    )
    streams = json.loads(raw).get("streams") or []
    if not streams:
        raise DecodeError(f"no video stream in {path}")
    s = streams[0]
    return {
        "width": float(s.get("width", 0)),
        "height": float(s.get("height", 0)),
        "duration": float(s.get("duration", 0.0) or 0.0),
    }


def decode(
    path: Path,
    *,
    fps: int = ANALYSIS_FPS,
    width: int = ANALYSIS_WIDTH,
    height: int = ANALYSIS_HEIGHT,
) -> DecodedClip:
    """Decode `path` to greyscale frames at the analysis basis.

    The defaults are the measurement basis (`thresholds.py`); overriding them invalidates
    every motion threshold.
    """
    if not path.exists():
        raise DecodeError(f"no such file: {path}")
    meta = probe(path)
    raw = _run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            f"fps={fps},scale={width}:{height}",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ],
        source=path,
    )
    stride = width * height
    if len(raw) < stride:
        raise DecodeError(f"decoded {len(raw)} bytes, need at least {stride}, from {path}")
    usable = (len(raw) // stride) * stride
    frames = np.frombuffer(raw[:usable], dtype=np.uint8).reshape(-1, height, width)
    return DecodedClip(
        frames=frames.astype(np.float32),
        fps=float(fps),
        source_width=int(meta["width"]),
        source_height=int(meta["height"]),
        duration_s=meta["duration"],
        path=path,
    )


def decode_image(
    path: Path, *, width: int = ANALYSIS_WIDTH, height: int = ANALYSIS_HEIGHT
) -> np.ndarray:
    """Load a still (an anchor or an extracted chain frame) at the analysis basis."""
    if not path.exists():
        raise DecodeError(f"no such file: {path}")
    raw = _run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:{height}",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ],
        source=path,
    )
    stride = width * height
    if len(raw) < stride:
        raise DecodeError(f"decoded {len(raw)} bytes for a still, need {stride}, from {path}")
    return np.frombuffer(raw[:stride], dtype=np.uint8).reshape(height, width).astype(np.float32)


def extract_first_frame(
    path: Path, *, width: int = ANALYSIS_WIDTH, height: int = ANALYSIS_HEIGHT
) -> np.ndarray:
    """The clip's true first frame -- what a viewer sees at the cut.

    Not the same thing as `DecodedClip.first_frame`. The `fps=6` filter resamples, and the
    frame it emits first differs from input frame 0 by a mean 4.57 on the reference corpus --
    enough to push a good chained join (3.35) past the 4.0 threshold (5.86). The join must be
    measured on the frame that is actually shown.
    """
    if not path.exists():
        raise DecodeError(f"no such file: {path}")
    raw = _run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:{height}",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ],
        source=path,
    )
    stride = width * height
    if len(raw) < stride:
        raise DecodeError(f"could not extract a first frame from {path}")
    return np.frombuffer(raw[:stride], dtype=np.uint8).reshape(height, width).astype(np.float32)


def extract_last_frame(
    path: Path, *, width: int = ANALYSIS_WIDTH, height: int = ANALYSIS_HEIGHT
) -> np.ndarray:
    """The clip's real final frame -- what the next clip must chain from."""
    if not path.exists():
        raise DecodeError(f"no such file: {path}")
    raw = _run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-sseof",
            "-0.1",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:{height}",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ],
        source=path,
    )
    stride = width * height
    if len(raw) < stride:
        raise DecodeError(f"could not extract a last frame from {path}")
    return np.frombuffer(raw[:stride], dtype=np.uint8).reshape(height, width).astype(np.float32)
