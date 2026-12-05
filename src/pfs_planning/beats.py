"""Beat grid consumption and duration quantization.

Two separate jobs that are easy to conflate:

  * **Beat snapping** is musical. It wants fractional seconds.
  * **Duration quantization** is a *capability* constraint: MiniMax H3 takes an integer
    4-15s and nothing else, so it is read from `Capabilities`, never hardcoded — a planner
    that hardcodes 4-15 is welded to one vendor (docs/02 §1).

Integer quantization is the binding constraint for every model shipped today, so beat
snapping only visibly matters for a model with `duration_integer_only = False`. It is still
done first, because the order matters: snap-then-quantize keeps the error under half a
second, quantize-then-snap can double it.

`docs/10` marks cut-to-beat sync **unvalidated** — the reference film's track was added by
hand. So this module snaps durations and reports section boundaries; it does not claim the
result is musically correct.
"""

from __future__ import annotations

from pathlib import Path

from pfs_contracts.domain import BeatGrid, Capabilities
from pfs_contracts.protocols import AudioAnalyzer

from ._base import Frozen

#: ~1 photo per 7s is S3's selection target (docs/08 §3), but the anti-freeze fix was
#: "use <=5s duration" (CLAUDE.md rule 5), and V5 makes anything longer pay for itself in
#: phases. So the planner's *default* clip is 5s and a longer film is achieved with more
#: photos, not with longer clips.
DEFAULT_SECONDS_PER_CLIP = 5.0
PREFERRED_MAX_SECONDS = 5

#: How far a section boundary may sit from a clip start and still be considered "at" it.
SECTION_SNAP_TOLERANCE_S = 2.0


class DurationPlan(Frozen):
    """Per-clip durations plus the start time of each clip in the finished film."""

    durations_s: tuple[int, ...]
    starts_s: tuple[float, ...]
    beat_s: float

    @property
    def total_runtime_s(self) -> int:
        return sum(self.durations_s)


def analyze_track(analyzer: AudioAnalyzer, track: Path) -> BeatGrid:
    """The one place this section touches a `Path`.

    The ownership rule that matters is that the planner never handles an *anchor* path — it
    emits `TransitionSpec`, and S6 resolves frames into `ClipSpec`. Reading the music track
    is not that; it is the `AudioAnalyzer` protocol's own signature. Kept in a single
    function so the boundary stays visible, and so `FilmPlanner` itself is Path-free.
    """
    return analyzer.analyze(track)


def beat_seconds(grid: BeatGrid) -> float:
    if grid.bpm <= 0:
        raise ValueError(f"bpm must be positive, got {grid.bpm}")
    return 60.0 / grid.bpm


def snap_to_beat(seconds: float, grid: BeatGrid, *, beats: int = 1) -> float:
    """Round `seconds` to the nearest whole multiple of `beats` beats, never below one."""
    unit = beat_seconds(grid) * beats
    steps = max(1, round(seconds / unit))
    return steps * unit


def quantize_duration(seconds: float, caps: Capabilities) -> int:
    """Clamp and round to something this model will actually accept.

    Returns an int unconditionally: `TransitionSpec.duration_s` and `ClipSpec.duration_s`
    are both `int` in the contract, so a model with `duration_integer_only = False` still
    gets an integer from the planner — the fractional freedom would have nowhere to live.
    """
    lo, hi = caps.duration_range
    if lo > hi:
        raise ValueError(f"invalid duration_range {caps.duration_range}")
    return int(min(max(round(seconds), lo), hi))


def _close_gap(durations: list[int], target_runtime_s: float, caps: Capabilities) -> list[int]:
    """Nudge individual clips by 1s each until the total is as close to target as it gets.

    Spreading the correction one second at a time keeps every clip legal and keeps the film
    even, instead of parking the whole remainder on one clip and pushing it to 15s.
    """
    lo, hi = caps.duration_range
    out = list(durations)
    if not out:
        return out
    guard = len(out) * (hi - lo + 1) + 1
    i = 0
    while guard > 0:
        guard -= 1
        total = sum(out)
        gap = target_runtime_s - total
        if abs(gap) < 0.5:
            break
        step = 1 if gap > 0 else -1
        moved = False
        for offset in range(len(out)):
            idx = (i + offset) % len(out)
            if lo <= out[idx] + step <= hi:
                out[idx] += step
                i = idx + 1
                moved = True
                break
        if not moved:
            break  # every clip is already at the rail; the target is unreachable
    return out


def plan_durations(
    grid: BeatGrid,
    n_clips: int,
    caps: Capabilities,
    *,
    target_runtime_s: float | None = None,
) -> DurationPlan:
    """Durations for `n_clips`, beat-snapped then quantized to what the model accepts."""
    if n_clips <= 0:
        raise ValueError(f"n_clips must be positive, got {n_clips}")

    if target_runtime_s is None:
        per_clip = min(DEFAULT_SECONDS_PER_CLIP, float(PREFERRED_MAX_SECONDS))
    else:
        if target_runtime_s <= 0:
            raise ValueError(f"target_runtime_s must be positive, got {target_runtime_s}")
        per_clip = target_runtime_s / n_clips

    base = quantize_duration(snap_to_beat(per_clip, grid), caps)
    durations = [base] * n_clips
    if target_runtime_s is not None:
        durations = _close_gap(durations, target_runtime_s, caps)

    starts: list[float] = []
    running = 0.0
    for d in durations:
        starts.append(running)
        running += d

    return DurationPlan(
        durations_s=tuple(durations),
        starts_s=tuple(starts),
        beat_s=beat_seconds(grid),
    )


def section_boundary_clips(
    grid: BeatGrid,
    plan: DurationPlan,
    *,
    tolerance_s: float = SECTION_SNAP_TOLERANCE_S,
) -> tuple[int, ...]:
    """Clip ordinals where a musical section starts.

    These are candidate segment boundaries: the reference film's own boundaries were the
    bumper cut and the cut-to-black at 0:36, i.e. places the *music* already changed. Clip 0
    is never returned — the film's opening is not a boundary within it.
    """
    if not plan.durations_s:
        return ()
    total = float(plan.total_runtime_s)
    found: set[int] = set()

    for boundary in grid.section_boundaries_s:
        if boundary <= 0.0 or boundary >= total:
            continue
        nearest = min(
            range(len(plan.starts_s)),
            key=lambda i: (abs(plan.starts_s[i] - boundary), i),
        )
        if nearest > 0 and abs(plan.starts_s[nearest] - boundary) <= tolerance_s:
            found.add(nearest)

    return tuple(sorted(found))
