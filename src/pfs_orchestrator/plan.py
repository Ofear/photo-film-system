"""The orchestrator's read-only view of a route (`docs/03 §1`).

Deliberately anaemic. Segment boundaries, clip order, durations and device choices are S4's
output; the orchestrator only needs enough shape to build a dependency graph and price a
reservation. There is no method here that chooses anything — if one appears, planning logic
has leaked across the boundary `docs/08 §3` draws around this section ("must not touch: any
stage's business logic — it only sequences").

The one structural fact this file exists to carry is the one that shapes everything else:
**clips serialize inside a segment and segments run in parallel** (`docs/01 §2`). Clip N+1's
`first_frame` is clip N's real extracted last frame, so the two cannot overlap; a segment
boundary is a deliberate hard cut where no chain frame is needed, so two segments can. That
is the entire reason segment boundaries exist as a first-class output rather than as an
ordering hint, and it is why latency is the longest segment rather than the whole film.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, model_validator


class BoundaryKind(StrEnum):
    """`segment.boundary_kind` (`docs/03 §1`)."""

    HARD_CUT = "hard_cut"  # a visible discontinuity is intended; no chain frame needed
    CHAIN_START = "chain_start"  # the film's opening segment


class ClipPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    clip_id: str
    ordinal: int
    from_asset_id: str
    to_asset_id: str
    duration_s: int
    resolution: str


class SegmentPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    segment_id: str
    ordinal: int
    boundary_kind: BoundaryKind
    clips: tuple[ClipPlan, ...]

    @model_validator(mode="after")
    def _has_clips_in_order(self) -> SegmentPlan:
        if not self.clips:
            raise ValueError(f"segment {self.segment_id} has no clips")
        ordinals = [c.ordinal for c in self.clips]
        if ordinals != sorted(ordinals):
            raise ValueError(
                f"segment {self.segment_id} clips are out of order: {ordinals}. Order is the "
                "chain, so an unsorted segment would build the wrong dependency edges"
            )
        return self

    @property
    def head(self) -> ClipPlan:
        """The only clip in the segment whose `first_frame` is an anchor, not a chain frame."""
        return self.clips[0]

    @property
    def tail(self) -> ClipPlan:
        """The last clip. Needs no chain-frame extraction: nothing follows it in this chain."""
        return self.clips[-1]


class FilmPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    tenant_id: str
    asset_ids: tuple[str, ...] = ()
    segments: tuple[SegmentPlan, ...]
    #: Per-clip retry budget the user approved at Gate B (`docs/06 §5.2`: default 2, max 3).
    #: The reservation is priced to this ceiling, not to the expected retry factor.
    retry_budget: int = 2

    #: True when this film was planned from a WRITTEN SCRIPT rather than from photographs.
    #:
    #: A film-level flag rather than a per-clip one, because the two routes have different
    #: STAGES, not just different clips. The photo route has to discover the film — understand
    #: every photo, curate the set, order it, quantize to a beat grid, choose a device per join.
    #: A scripted film was already decided by its author, so none of those steps has work to do,
    #: and `build_job_graph` builds a shorter graph for it. A film that was half one and half the
    #: other would need both shapes at once, which is why `translate_plan` refuses a mixed plan.
    #:
    #: What a scripted film still runs: INGEST and ANCHORS for the reference images, GATE A (a
    #: human sees what will be referenced -- `CLAUDE.md` rule 8 does not get an exemption for
    #: being scripted), GATE B, and then every generation stage unchanged.
    scripted: bool = False

    #: True when the ROUTE was supplied rather than discovered, while the clips are still
    #: ordinary photo-to-photo keyframe transitions.
    #:
    #: `scripted` used to answer two different questions at once, and they came apart the first
    #: time an author handed us rendered target frames in a fixed order:
    #:
    #:   1. **which stages run** -- does the film have to be discovered from photographs, or was
    #:      the order, the lengths and the joins already decided;
    #:   2. **which generation mode** -- reference mode from a written scene, or keyframe mode
    #:      between two anchors.
    #:
    #: A film of supplied frames answers "already decided" to the first and "keyframe" to the
    #: second, and one flag cannot say both. Left alone, `_story` would call `FilmPlanner.plan`
    #: and overwrite the very route its author supplied.
    #:
    #: So this field answers only question 1. Question 2 stays where it was, read per clip off
    #: `TransitionSpec.is_scripted` -- so a pre-planned film still chains, still gets CHAIN_FRAME
    #: steps, and still generates in `GenMode.KEYFRAME`.
    #:
    #: What it skips is exactly what the scripted route skips and for the same reason: UNDERSTAND,
    #: CURATE, STORY and BEAT_GRID have nothing to discover. **GATE A still runs** -- rule 8 gets
    #: no exemption for a film whose frames arrived pre-rendered, and a supplied set is no more
    #: trustworthy than a discovered one.
    pre_planned: bool = False

    @property
    def discovers_its_route(self) -> bool:
        """Whether stages 2-5 and 7 have work to do. The graph's own question, named once.

        Read this rather than testing the two flags: `scripted` and `pre_planned` arrive at the
        same answer here by different paths, and a second copy of that reasoning in the graph is
        how the two would eventually disagree.
        """
        return not (self.scripted or self.pre_planned)

    @model_validator(mode="after")
    def _validate(self) -> FilmPlan:
        if not self.segments:
            raise ValueError("a film needs at least one segment")
        if self.scripted and self.pre_planned:
            # Both mean "the author decided", but they decided DIFFERENT things: a scripted film
            # supplied scenes and generates in reference mode, a pre-planned one supplied frames
            # and generates in keyframe mode. A plan claiming both has no single generation mode,
            # and `_build_clip_spec` would pick one silently.
            raise ValueError(
                "a film cannot be both scripted and pre_planned: the first generates in "
                "reference mode from written scenes, the second in keyframe mode between "
                "supplied frames"
            )
        if not 1 <= self.retry_budget <= 3:
            raise ValueError(f"retry_budget must be 1-3 (docs/06 §5.2); got {self.retry_budget}")
        seen: set[str] = set()
        for segment in self.segments:
            for clip in segment.clips:
                if clip.clip_id in seen:
                    raise ValueError(f"duplicate clip_id {clip.clip_id!r}")
                seen.add(clip.clip_id)
        return self

    @property
    def clips(self) -> tuple[ClipPlan, ...]:
        return tuple(c for s in self.segments for c in s.clips)

    def segment_of(self, clip_id: str) -> SegmentPlan:
        for segment in self.segments:
            if any(c.clip_id == clip_id for c in segment.clips):
                return segment
        raise KeyError(clip_id)

    def clip(self, clip_id: str) -> ClipPlan:
        for candidate in self.clips:
            if candidate.clip_id == clip_id:
                return candidate
        raise KeyError(clip_id)

    def predecessor_of(self, clip_id: str) -> ClipPlan | None:
        """The clip whose real last frame becomes this clip's `first_frame`, or None at a
        segment head — where the anchor image is the first frame and no chain edge exists."""
        segment = self.segment_of(clip_id)
        for index, clip in enumerate(segment.clips):
            if clip.clip_id == clip_id:
                return segment.clips[index - 1] if index else None
        raise KeyError(clip_id)


__all__ = ["BoundaryKind", "ClipPlan", "FilmPlan", "SegmentPlan"]
