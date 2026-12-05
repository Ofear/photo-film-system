"""Measurement of a finished film. This is where the section's claims get their numbers.

*"Measure, don't eyeball"* (`CLAUDE.md`): a frozen tail looks great in a contact sheet, and a
41%-frozen clip was praised on that basis. The same applies to a splice — a 1-frame stall is
invisible in any still, and the only way to know a film has none is to measure every join.

Three claims, three instruments:

| Claim | Function | What it measures |
|---|---|---|
| cut points match the plan | `verify_placement` | each cut shows the planned source frame |
| no 1-frame stalls at joins | `join_stalls` | the pair spanning a cut is a duplicate |
| no audible ambience jumps | `audio.AmbiencePlan` | level step across each join |

**Why cut points are verified by frame identity and not by a scene-change detector.** The obvious
instrument — find the diff spikes, compare them to the plan — was implemented, run against the
reference film, and is the wrong tool, which is worth recording because it looks right. Measured
on the 4215-frame reference film: **only 2 of its 24 cuts produce a diff peak at all.** That is
the system *working*. A chained join measures 2.1-4.2 against a median in-clip consecutive diff of
7.0, so the cut is quieter than the motion inside the shots — which is precisely the point of
chaining from the previous clip's real last frame. `detect_cuts` is kept for hard cuts and for
detecting a splice nobody planned, but a film whose cuts it cannot find is a well-made film.

`join_score` and `brightness_drift` deliberately mirror QC's metrics 1 and 2 (mean absolute
difference and signed mean-luma change over greyscale frames at the analysis basis) so the
numbers here are comparable with the corpus's recorded 2.6-3.7 chained and 12.02/12.94 unchained
joins. They are re-implemented rather than imported because a section consumes another section's
work as a fake, never as its code (`docs/08 §1`); if the two definitions ever drift the corpus
numbers stop matching, which is a loud failure rather than a silent one.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .ffmpeg import ffmpeg_exe, probe

#: Analysis basis. 320x180 greyscale matches the QC engine's decode basis, so a join measured
#: here is the same number QC would report. Small enough that a 4215-frame film decodes into
#: ~240 MB of float32 — hence `decode_grey`'s `dtype=np.uint8` storage and lazy float maths.
ANALYSIS_WIDTH = 320
ANALYSIS_HEIGHT = 180

#: A pair of frames whose mean absolute difference is below this is "the same frame again".
#: Measured, not chosen: a duplicated frame through a real H.264 re-encode comes back at exactly
#: **0.0000** (verified at both 32x18 and 320x180 — the encoder reproduces an identical frame
#: identically), while the tightest genuine join on the reference film measures **0.129** (frame
#: 1192, the hand assembly's own jump cut inside a near-static passage of `clip_06`). 0.10 sits
#: between the two with an order of magnitude of headroom on the side that matters.
STALL_DIFF_MAX = 0.10

#: A cut is a diff spike this many times the median. Calibrated against the reference film, where
#: hard cuts measure 10-33 and the median in-clip consecutive diff is 7.0 — these clips are
#: deliberately full of motion, so the ratio has to clear an occluder filling the lens.
CUT_RATIO = 4.0
CUT_ABS_MIN = 8.0


def decode_grey(
    video: Path,
    *,
    width: int = ANALYSIS_WIDTH,
    height: int = ANALYSIS_HEIGHT,
    fps: float | None = None,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> np.ndarray:
    """Decode `video` to an (N, H, W) uint8 greyscale array.

    Streams raw frames over a pipe rather than writing PNGs: a 4215-frame film at 2.5K would be
    ~24 GB of intermediate stills, and the frame *order* is what matters here — a numbered-file
    approach re-derives it from filenames, which is one more place to lose a frame.

    `fps=None` means "every frame, at the source's own rate", which is required for anything
    frame-indexed. Passing an fps resamples and silently renumbers every frame, so the default
    is the safe one.
    """
    video = Path(video)
    args = [ffmpeg_exe(), "-nostdin", "-hide_banner"]
    if start_s is not None:
        args += ["-ss", f"{start_s:.6f}"]
    args += ["-i", str(video)]
    if duration_s is not None:
        args += ["-t", f"{duration_s:.6f}"]
    vf = [f"scale={width}:{height}"]
    if fps is not None:
        vf.insert(0, f"fps={fps}")
    args += [
        "-map",
        "0:v:0",
        "-vf",
        ",".join(vf),
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    proc = subprocess.run(args, capture_output=True, check=True)
    frame_bytes = width * height
    count = len(proc.stdout) // frame_bytes
    if count == 0:
        raise ValueError(f"{video}: decoded zero frames")
    return np.frombuffer(proc.stdout[: count * frame_bytes], dtype=np.uint8).reshape(
        count, height, width
    )


def decode_frames_at(
    video: Path,
    first: int,
    count: int = 1,
    *,
    width: int = ANALYSIS_WIDTH,
    height: int = ANALYSIS_HEIGHT,
) -> np.ndarray:
    """Decode `count` frames starting at source frame `first`, exactly.

    Selects on the decoded frame ordinal (`between(n, a, b)`) and decodes the file from its start.
    That is slower than seeking and it is the only correct option here: these generations have a
    single keyframe, so a keyframe-accurate seek lands on frame 0, and an accurate seek depends on
    the container's duration, which is stored to 10 ms — a quarter of a frame at 24 fps. The
    frame ordinal has no such ambiguity.
    """
    if first < 0 or count < 1:
        raise ValueError(f"first must be >= 0 and count >= 1, got {first}, {count}")
    last = first + count - 1
    args = [
        ffmpeg_exe(),
        "-nostdin",
        "-hide_banner",
        "-i",
        str(video),
        "-map",
        "0:v:0",
        "-vf",
        f"select='between(n\\,{first}\\,{last})',scale={width}:{height}",
        "-vsync",
        "0",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    proc = subprocess.run(args, capture_output=True, check=True)
    frame_bytes = width * height
    n = len(proc.stdout) // frame_bytes
    if n == 0:
        raise ValueError(f"{video}: no frames at {first}..{last}")
    return np.frombuffer(proc.stdout[: n * frame_bytes], dtype=np.uint8).reshape(n, height, width)


def mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a.astype(np.float32) - b.astype(np.float32)).mean())


def join_score(prev_last: np.ndarray, first: np.ndarray) -> float:
    """QC metric 1's definition: mean absolute difference across a join."""
    return mean_abs_diff(prev_last, first)


def brightness_drift(prev_last: np.ndarray, first: np.ndarray) -> float:
    """QC metric 2's definition: signed mean-luma change across a join."""
    return float(first.astype(np.float32).mean() - prev_last.astype(np.float32).mean())


def frame_diffs(frames: np.ndarray) -> np.ndarray:
    """Mean absolute difference between each consecutive pair. Length N-1."""
    a = frames[:-1].astype(np.float32)
    b = frames[1:].astype(np.float32)
    return np.abs(b - a).mean(axis=(1, 2))


@dataclass(frozen=True)
class Stall:
    """A near-duplicate consecutive pair: `frame` and `frame + 1` are the same picture.

    Carries the measured difference so a report can say *how* identical, and so a borderline
    case is arguable from the number instead of from the threshold.
    """

    frame: int
    diff: float

    def timestamp_s(self, fps: float) -> float:
        """Seconds, given the film's rate. Not stored: a `Stall` is found in a frame array that
        does not know its own frame rate, and inventing a default would put "0.0s" in a report."""
        return self.frame / fps if fps else 0.0


def stalls_at(
    frames: np.ndarray,
    positions: tuple[int, ...],
    *,
    window: int = 2,
    threshold: float = STALL_DIFF_MAX,
) -> tuple[Stall, ...]:
    """Near-duplicate pairs within `window` frames of each position in `positions`.

    Targeted at the joins rather than run over the whole film on purpose: a legitimately static
    passage — the end card's frozen tail, which `docs/01 §8` says is *correct* — is full of
    duplicate pairs, and a whole-film scan would report the one place a stall is intended and
    bury the ones that are not.
    """
    diffs = frame_diffs(frames)
    found: list[Stall] = []
    seen: set[int] = set()
    for pos in positions:
        lo = max(0, pos - window - 1)
        hi = min(len(diffs), pos + window)
        for idx in range(lo, hi):
            if idx not in seen and diffs[idx] < threshold:
                seen.add(idx)
                found.append(Stall(frame=idx, diff=float(diffs[idx])))
    return tuple(sorted(found, key=lambda s: s.frame))


def join_pair_diffs(frames: np.ndarray, cuts: tuple[int, ...]) -> tuple[float, ...]:
    """The difference across each cut: frame `cut - 1` against frame `cut`, and nothing else.

    Narrower than `stalls_at` on purpose. A window around the cut also catches the *source clip's*
    own frozen tail — and two of those are documented, accepted flaws in the reference film
    (`clip_14` is 41% frozen, `clip_23b`'s frozen final second is *correct* for an end card). Those
    are QC's business. Assembly's business is the one pair the splice creates.
    """
    diffs = frame_diffs(frames)
    out: list[float] = []
    for cut in cuts:
        if not 1 <= cut <= len(diffs):
            raise ValueError(f"cut {cut} outside 1..{len(diffs)}")
        out.append(float(diffs[cut - 1]))
    return tuple(out)


def join_stalls(
    frames: np.ndarray, cuts: tuple[int, ...], *, threshold: float = STALL_DIFF_MAX
) -> tuple[Stall, ...]:
    """Cuts whose spanning pair is a duplicated frame. Empty is the passing result.

    This is the measurement behind "no 1-frame stalls at joins" (AC-M1-08).
    """
    return tuple(
        Stall(frame=cut, diff=diff)
        for cut, diff in zip(cuts, join_pair_diffs(frames, cuts), strict=True)
        if diff < threshold
    )


@dataclass(frozen=True)
class PlacedCut:
    """One cut's placement evidence.

    `best_offset` is how far from the planned source frame the film's actual frame was found:
    0 means the render put exactly the planned frame at exactly the planned position.

    `ambiguous` records that the planned frame and its neighbour are indistinguishable at the
    measurement's noise floor — which happens whenever a clip is near-static at its boundary, and
    is a limit of the instrument rather than a defect in the film. Kept as a separate field so a
    report can say "21 exact, 3 indistinguishable" rather than "3 wrong".
    """

    timeline_frame: int
    source: str
    planned_src_frame: int
    #: (source frame, difference to the film's frame) for every candidate examined. Keyed by
    #: source frame rather than by position in a window, so no caller has to re-derive which
    #: entry is the planned one — that arithmetic is exactly where an off-by-one hides.
    diffs: tuple[tuple[int, float], ...]
    noise_margin: float

    @property
    def best_src_frame(self) -> int:
        return min(self.diffs, key=lambda pair: pair[1])[0]

    @property
    def best_diff(self) -> float:
        return min(diff for _, diff in self.diffs)

    @property
    def planned_diff(self) -> float:
        return next(diff for frame, diff in self.diffs if frame == self.planned_src_frame)

    @property
    def best_offset(self) -> int:
        return self.best_src_frame - self.planned_src_frame

    @property
    def exact(self) -> bool:
        return self.best_offset == 0

    @property
    def ambiguous(self) -> bool:
        return abs(self.planned_diff - self.best_diff) < self.noise_margin

    @property
    def ok(self) -> bool:
        return self.exact or (abs(self.best_offset) <= 1 and self.ambiguous)


def detect_cuts(
    frames: np.ndarray,
    *,
    ratio: float = CUT_RATIO,
    abs_min: float = CUT_ABS_MIN,
) -> tuple[int, ...]:
    """Frames that begin a new shot, found from the diff series alone.

    Returned values are the index of the *first frame after* the discontinuity, matching
    `Timeline.cut_frames`, so the two tuples can be compared directly.

    A ratio against the *global median* rather than a fixed threshold, because these films are
    deliberately full of motion — an occluder filling the lens produces large legitimate diffs,
    and any absolute threshold that survives a milk pour misses a cut between two similar
    interiors. `abs_min` then suppresses the pathological case of an almost-static film where
    the median is near zero and every flicker is four times it.
    """
    diffs = frame_diffs(frames)
    if diffs.size == 0:
        return ()
    median = float(np.median(diffs))
    floor = max(abs_min, median * ratio)
    return tuple(int(i) + 1 for i in np.flatnonzero(diffs > floor))


@dataclass(frozen=True)
class CutComparison:
    """How closely one cut list matches another.

    `matched` pairs an expected cut with the detected cut nearest to it. `max_error_frames` is
    the claim: 0 means every cut landed on exactly the planned frame.
    """

    expected: tuple[int, ...]
    detected: tuple[int, ...]
    tolerance: int
    matched: tuple[tuple[int, int], ...]
    missing: tuple[int, ...]
    spurious: tuple[int, ...]

    @property
    def max_error_frames(self) -> int:
        return max((abs(e - d) for e, d in self.matched), default=0)

    @property
    def ok(self) -> bool:
        return not self.missing and self.max_error_frames <= self.tolerance


def compare_cuts(
    expected: tuple[int, ...], detected: tuple[int, ...], *, tolerance: int = 1
) -> CutComparison:
    """Match `detected` cuts to `expected` ones within `tolerance` frames.

    Spurious detections are reported, not treated as failure: a cut *within* a source clip is a
    real thing in this corpus (`clip_06` is used twice with 17 frames removed from its middle,
    which is a genuine visible cut the plan also contains) and a detector that fires on a
    hard-cut-like moment inside a clip is being honest about the picture. The graded number is
    whether every planned cut is where it was planned.
    """
    remaining = list(detected)
    matched: list[tuple[int, int]] = []
    missing: list[int] = []
    for want in expected:
        if not remaining:
            missing.append(want)
            continue
        best = min(remaining, key=lambda d: abs(d - want))
        if abs(best - want) <= tolerance:
            matched.append((want, best))
            remaining.remove(best)
        else:
            missing.append(want)
    return CutComparison(
        expected=tuple(expected),
        detected=tuple(detected),
        tolerance=tolerance,
        matched=tuple(matched),
        missing=tuple(missing),
        spurious=tuple(remaining),
    )


#: How close two candidate source frames have to be for the instrument to call it a tie. Measured
#: on the reference film: a correctly placed frame differs from the film's rendered frame by
#: 1.0-2.2 purely from the re-encode and the rescale, so 0.5 is well inside that floor and only
#: fires where consecutive source frames are genuinely near-identical.
PLACEMENT_NOISE_MARGIN = 0.5


@dataclass(frozen=True)
class PlacementCheck:
    """Whether the render put the planned source frames at the planned timeline frames."""

    cuts: tuple[PlacedCut, ...]

    @property
    def exact(self) -> int:
        return sum(1 for c in self.cuts if c.exact)

    @property
    def ambiguous(self) -> tuple[PlacedCut, ...]:
        return tuple(c for c in self.cuts if not c.exact and c.ambiguous)

    @property
    def misplaced(self) -> tuple[PlacedCut, ...]:
        return tuple(c for c in self.cuts if not c.ok)

    @property
    def ok(self) -> bool:
        return not self.misplaced

    @property
    def summary(self) -> str:
        return (
            f"{self.exact}/{len(self.cuts)} cuts land on exactly the planned source frame; "
            f"{len(self.ambiguous)} indistinguishable from a neighbour; "
            f"{len(self.misplaced)} misplaced"
        )


def verify_placement(
    film: Path,
    timeline: object,  # a `Timeline`; loosely annotated to keep this module import-light
    *,
    window: int = 1,
    width: int = ANALYSIS_WIDTH,
    height: int = ANALYSIS_HEIGHT,
    noise_margin: float = PLACEMENT_NOISE_MARGIN,
) -> PlacementCheck:
    """Check every item's first frame in `film` against its source.

    For each item, the film's frame at the item's start is compared with the source's planned
    frame and its neighbours within `window`. If the planned frame is the closest match, that cut
    is where it was planned — which is a stronger statement than "a discontinuity was detected
    near the right timestamp", and it works on a film whose cuts are deliberately invisible.

    Stills are skipped: an end card has one source frame, so there is no neighbour to confuse it
    with and nothing to verify.
    """
    frames = decode_grey(film, width=width, height=height)
    checks: list[PlacedCut] = []
    for item, start in zip(timeline.items, timeline.starts, strict=True):
        if item.is_still or start >= frames.shape[0]:
            continue
        first = max(0, item.src_in - window)
        count = item.src_in + window - first + 1
        candidates = decode_frames_at(item.source, first, count, width=width, height=height)
        rendered = frames[start]
        diffs = tuple(
            (first + offset, mean_abs_diff(rendered, candidate))
            for offset, candidate in enumerate(candidates)
        )
        checks.append(
            PlacedCut(
                timeline_frame=start,
                source=item.name,
                planned_src_frame=item.src_in,
                diffs=diffs,
                noise_margin=noise_margin,
            )
        )
    return PlacementCheck(cuts=tuple(checks))


@dataclass(frozen=True)
class TrimDecision:
    """Whether one chained clip's first frame is really a duplicate of its predecessor's last.

    `docs/01 §8` says to trim one frame off the start of every chained clip because the shared
    anchor frame is duplicated across the join. Measured on all 14 chained joins of the reference
    film, it is **not** duplicated: the joins land at 2.15-4.16, not at 0, because the model
    honours `first_frame` only to about 3.5 (`CLAUDE.md` rule 6) rather than reproducing it. So on
    that film the trim removes a frame that was never a repeat — and at one join (`clip_15` ->
    `clip_16b`) it makes the join measurably worse, 2.53 -> 10.06, because the next clip's second
    frame has already moved.

    This type is the measured alternative to the unconditional rule: trim when the first frame
    really is a repeat, keep it when it is not. The default stays the documented rule; see
    `docs/ccr/assembly-shared-frame-trim-should-be-measured.md`.
    """

    join_as_is: float
    join_if_trimmed: float
    threshold: float = STALL_DIFF_MAX

    @property
    def is_duplicate(self) -> bool:
        return self.join_as_is < self.threshold

    @property
    def should_trim(self) -> bool:
        return self.is_duplicate

    @property
    def cost_of_trimming(self) -> float:
        """How much worse the join gets if the frame is trimmed anyway. Positive means worse."""
        return self.join_if_trimmed - self.join_as_is


def decide_shared_trim(
    prev_last: np.ndarray,
    first: np.ndarray,
    second: np.ndarray,
    *,
    threshold: float = STALL_DIFF_MAX,
) -> TrimDecision:
    """Measure whether the shared anchor frame is actually duplicated at one join."""
    return TrimDecision(
        join_as_is=join_score(prev_last, first),
        join_if_trimmed=join_score(prev_last, second),
        threshold=threshold,
    )


@dataclass(frozen=True)
class FilmMeasurement:
    """Everything measured about one assembled film, in one object for the report."""

    path: Path
    frames: int
    fps: float
    duration_s: float
    expected_cuts: tuple[int, ...]
    join_diffs: tuple[float, ...]
    stalls: tuple[Stall, ...]
    detected_cuts: tuple[int, ...]

    @property
    def visible_cuts(self) -> CutComparison:
        """How many planned cuts a scene-change detector can find. Low is good, not bad — see the
        module docstring."""
        return compare_cuts(self.expected_cuts, self.detected_cuts, tolerance=1)

    @property
    def summary(self) -> str:
        tightest = min(self.join_diffs) if self.join_diffs else 0.0
        return (
            f"{self.path.name}: {self.frames} frames @ {self.fps:g}fps "
            f"({self.duration_s:.3f}s) · {len(self.expected_cuts)} joins, "
            f"tightest pair {tightest:.3f} · stalls: {len(self.stalls)} · "
            f"{len(self.visible_cuts.matched)} of the cuts are visible to a scene detector"
        )


def measure_film(path: Path, expected_cuts: tuple[int, ...]) -> FilmMeasurement:
    """Decode `path` once and measure every join in it."""
    frames = decode_grey(path)
    info = probe(path)
    return FilmMeasurement(
        path=Path(path),
        frames=int(frames.shape[0]),
        fps=info.fps,
        duration_s=info.duration_s,
        expected_cuts=tuple(expected_cuts),
        join_diffs=join_pair_diffs(frames, tuple(expected_cuts)),
        stalls=join_stalls(frames, tuple(expected_cuts)),
        detected_cuts=detect_cuts(frames),
    )
