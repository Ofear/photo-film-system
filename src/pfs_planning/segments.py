"""Segment boundaries — the output every downstream parallelism depends on.

Chaining (clip N+1's `first_frame` = clip N's *extracted real last frame*) is what turns a
12-point join into a 2.6-3.7 one, and it imposes a hard serial dependency. A **segment** is a
run of clips that must be generated in order; segments generate in parallel, so wall-clock is
the longest segment, not the film. Splitting the reference film's 23 clips into 4 segments cut
generation time roughly 4x, and a failure inside a segment blocks only that segment's tail.

A boundary is therefore a place where the chain is *deliberately* broken, and there are
exactly three honest reasons to break it (`boundary_kind` records which — the column exists in
docs/03):

  * **HARD_CUT** — the clip that starts the segment is itself a deliberate discontinuity: no
    device fit the pair, so the planner cut rather than faked a transition.
  * **CHAIN_START** — the music already changed here (a section boundary), so the visible jump
    reads as an edit. The reference film's own boundaries were exactly this: the bumper cut and
    the cut-to-black at 0:36.
  * **CHAIN_START** again, for a purely mechanical split when a segment grows long enough that
    it, and not the film, becomes the latency floor.

The third reason is a real trade, not free parallelism: breaking the chain costs join quality
at that one point (~11.65 instead of ~3), so the cap is deliberately loose and is the last
reason applied, never the first.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from ._base import Frozen

#: Above this many clips a segment becomes the film's latency floor. 6 keeps a 23-clip film
#: at 4-5 segments, which is the split measured to cut wall-clock ~4x.
MAX_CLIPS_PER_SEGMENT = 6


class BoundaryKind(StrEnum):
    """Mirrors `segment.boundary_kind` in docs/03."""

    HARD_CUT = "hard_cut"
    CHAIN_START = "chain_start"


class Segment(Frozen):
    """A run of clips generated serially. Segments run in parallel."""

    ordinal: int
    boundary_kind: BoundaryKind
    clip_ordinals: tuple[int, ...]

    @property
    def length(self) -> int:
        return len(self.clip_ordinals)

    @property
    def first_clip(self) -> int:
        return self.clip_ordinals[0]

    @property
    def last_clip(self) -> int:
        return self.clip_ordinals[-1]


def _mechanical_splits(
    n_clips: int, natural: set[int], max_clips_per_segment: int
) -> set[int]:
    """Extra boundaries so no run exceeds the cap, placed as late as the cap allows.

    Late rather than evenly: every split costs a join, so a run of 7 with a cap of 6 should
    lose one join at clip 6, not two by being halved.
    """
    extra: set[int] = set()
    starts = sorted({0} | natural)
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else n_clips
        cursor = start
        while end - cursor > max_clips_per_segment:
            cursor += max_clips_per_segment
            extra.add(cursor)
    return extra


def place_boundaries(
    n_clips: int,
    *,
    hard_cut_clips: Iterable[int] = (),
    section_start_clips: Iterable[int] = (),
    max_clips_per_segment: int = MAX_CLIPS_PER_SEGMENT,
) -> tuple[Segment, ...]:
    """Partition `n_clips` into segments.

    `hard_cut_clips` are ordinals of clips whose *role* is HARD_CUT — each one opens a
    segment, because a clip that is itself a deliberate discontinuity has nothing to chain
    from. `section_start_clips` come from the beat grid.

    A boundary at clip 0 is dropped: the first clip starts the first segment by definition,
    and recording it as a boundary would double-count it.
    """
    if n_clips < 0:
        raise ValueError(f"n_clips must not be negative, got {n_clips}")
    if n_clips == 0:
        return ()
    if max_clips_per_segment < 1:
        raise ValueError(f"max_clips_per_segment must be >= 1, got {max_clips_per_segment}")

    hard = {c for c in hard_cut_clips if 0 < c < n_clips}
    sections = {c for c in section_start_clips if 0 < c < n_clips} - hard
    natural = hard | sections
    mechanical = _mechanical_splits(n_clips, natural, max_clips_per_segment) - natural

    starts = sorted({0} | natural | mechanical)
    segments: list[Segment] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else n_clips
        kind = BoundaryKind.HARD_CUT if start in hard else BoundaryKind.CHAIN_START
        segments.append(
            Segment(
                ordinal=i,
                boundary_kind=kind,
                clip_ordinals=tuple(range(start, end)),
            )
        )
    return tuple(segments)


def segment_of_clip(segments: Iterable[Segment], clip_ordinal: int) -> Segment:
    for segment in segments:
        if clip_ordinal in segment.clip_ordinals:
            return segment
    raise KeyError(f"clip {clip_ordinal} is in no segment")


def longest_segment(segments: Iterable[Segment]) -> int:
    """The film's latency floor, in clips."""
    return max((s.length for s in segments), default=0)
