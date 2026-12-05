"""The film as frame arithmetic. No ffmpeg, no I/O — pure, so cut points are testable.

Everything about *where the cuts land* is decided here and nowhere else. The encoder renders a
`Timeline`; it never decides one. That split is what lets the cut points be compared against the
hand-assembled `Dairyco-2026.kdenlive` without encoding anything at all.

Two rules from `docs/01 §8` live in `plan_timeline`:

* **Trim one frame off the start of every chained clip.** Clip N+1 was generated *from* clip N's
  real last frame, so that frame exists in both files. Splicing them unmodified plays it twice —
  a 1-frame stall at every join, which is AC-M1-08's "no 1-frame stalls" in the user's own words:
  *"those tiny things make the work longer."*
* **Do not crossfade to hide it.** A crossfade reintroduces the dissolve the whole project
  rejects (`CLAUDE.md` rule 4). The fix is a trim, and the trim has to be exact.

`ClipRole.END_CARD` is the one place a frozen tail is correct, so the end card is never
tail-trimmed to remove a hold.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from pfs_contracts.domain import ClipRole
from pfs_contracts.domain.values import ClipCut

from .repair import JoinRepair

#: The reference film's basis: `Dairyco-2026.kdenlive` is a 2560x1440 24 fps project and every
#: generation in the corpus is 24 fps. Assembly still reads fps from the timeline rather than
#: assuming it, because a model with a different fps is a routing option, not a rewrite.
DEFAULT_FPS = 24


class TimelineError(ValueError):
    """An arithmetically impossible timeline. Raised at build time, before any encode."""


@dataclass(frozen=True)
class Item:
    """One contiguous run of one source on the finished film.

    Frames, not seconds. Seconds are a rounding accident waiting to happen: at 24 fps a
    single frame is 41.67 ms, and the reference project's header durations are printed to
    10 ms, so any timeline expressed in seconds is a quarter-frame away from wrong before it
    starts.

    `src_in` is the first source frame used, `length` the number of frames taken. Both are
    absolute source frame numbers so an item is checkable against the source's real frame
    count without knowing anything about its neighbours.
    """

    source: Path
    src_in: int = 0
    length: int = 0
    role: ClipRole = ClipRole.BODY
    #: A still (end card, logo card) is looped for `length` frames and carries no audio.
    is_still: bool = False
    #: Frames removed from the head as the shared-anchor trim. Recorded rather than folded
    #: silently into `src_in`, because "did the trim happen?" is a question the assembly
    #: report has to answer per join, and a bare `src_in=1` cannot distinguish a trim from an
    #: editorial choice.
    shared_frame_trim: int = 0
    label: str = ""
    #: Optional geometric/photometric join repair (`repair.py`, AC-M1-03b). None by default:
    #: chaining is the default and auto-repair is gated until it is measured green.
    repair: JoinRepair | None = None

    def __post_init__(self) -> None:
        if self.length <= 0:
            raise TimelineError(f"{self.source.name}: length must be > 0, got {self.length}")
        if self.src_in < 0:
            raise TimelineError(f"{self.source.name}: src_in must be >= 0, got {self.src_in}")

    @property
    def src_out(self) -> int:
        """One past the last source frame used, i.e. an exclusive end."""
        return self.src_in + self.length

    @property
    def name(self) -> str:
        return self.label or self.source.name


@dataclass(frozen=True)
class Timeline:
    """An ordered, gapless sequence of items at one frame rate.

    Gapless is a property, not a hope: item K starts exactly where item K-1 ended, so
    `cut_frames` is a running sum and there is no way to express a hole. The hand-assembled
    reference project uses two overlapping video tracks; `kdenlive.read_project` flattens
    those into this shape, and the flattening is where "which track wins" is decided.
    """

    items: tuple[Item, ...]
    fps: int = DEFAULT_FPS
    #: Optional music bed. Purely descriptive here; `audio.py` turns it into a filtergraph.
    music: MusicBed | None = None

    def __post_init__(self) -> None:
        if not self.items:
            raise TimelineError("a timeline needs at least one item")
        if self.fps <= 0:
            raise TimelineError(f"fps must be > 0, got {self.fps}")

    @property
    def total_frames(self) -> int:
        return sum(i.length for i in self.items)

    @property
    def duration_s(self) -> float:
        return self.total_frames / self.fps

    @property
    def starts(self) -> tuple[int, ...]:
        """Timeline frame at which each item begins. `starts[0]` is always 0."""
        out: list[int] = []
        t = 0
        for item in self.items:
            out.append(t)
            t += item.length
        return tuple(out)

    @property
    def cut_frames(self) -> tuple[int, ...]:
        """The cuts: every item boundary except the film's start.

        This is the tuple compared against the hand assembly. The film's first frame is not a
        cut, and the last frame is not a cut either — `total_frames` covers the tail.
        """
        return self.starts[1:]

    @property
    def cut_seconds(self) -> tuple[float, ...]:
        return tuple(f / self.fps for f in self.cut_frames)

    def frame_to_source(self, frame: int) -> tuple[Item, int]:
        """Map a timeline frame back to (item, source frame). Used by the measurement tools
        to say *which clip* a defect is in, not just where in the film."""
        if not 0 <= frame < self.total_frames:
            raise TimelineError(f"frame {frame} outside 0..{self.total_frames - 1}")
        for item, start in zip(self.items, self.starts, strict=True):
            if frame < start + item.length:
                return item, item.src_in + (frame - start)
        raise TimelineError("unreachable")  # pragma: no cover

    def with_music(self, music: MusicBed | None) -> Timeline:
        return replace(self, music=music)


@dataclass(frozen=True)
class MusicBed:
    """A track laid under the film.

    `start_frame` exists because the reference film starts its song at frame 730 (30.417 s) —
    after the bumper and the opening titles — rather than at zero. A bed that always starts at
    zero is a different film.
    """

    source: Path
    start_frame: int = 0
    #: Bed level relative to unity. -13 dB sits the song under dialogue-free ambience without
    #: burying it; it is the starting point for the ducking below, not a mastering decision.
    gain_db: float = -13.0
    #: How far the bed drops while clip ambience is present. 0 disables ducking.
    duck_db: float = -6.0
    #: Frames of fade-out at the end of the film. The hand assembly ends on a volume fade to
    #: zero (`volume gain=1 end=0` on the music entry), so this is not an invention.
    fade_out_frames: int = 48

    def __post_init__(self) -> None:
        if self.start_frame < 0:
            raise TimelineError(f"music start_frame must be >= 0, got {self.start_frame}")
        if self.fade_out_frames < 0:
            raise TimelineError("music fade_out_frames must be >= 0")


@dataclass(frozen=True)
class ClipInput:
    """A generated clip as the orchestrator hands it over.

    `chained` is the fact that decides the trim, and it is an input rather than something
    assembly infers: only the generation worker knows whether this clip's `first_frame` was
    the previous clip's extracted last frame (`docs/02 §2`, `ClipSpec.first_frame`). Inferring
    it from pixels would mean guessing, and guessing wrong in the safe direction leaves a
    1-frame stall in the delivered film.
    """

    source: Path
    n_frames: int
    role: ClipRole = ClipRole.BODY
    chained: bool = False
    is_still: bool = False
    label: str = ""
    #: Frames to drop from the tail, e.g. a measured frozen tail on a clip that is not an end
    #: card. Editorial; assembly never decides it, it only applies it.
    tail_trim: int = 0
    extra_head_trim: int = 0
    metadata: dict[str, str] = field(default_factory=dict)


def plan_timeline(
    clips: Sequence[ClipInput],
    *,
    fps: int = DEFAULT_FPS,
    trim_shared_frame: bool = True,
    music: MusicBed | None = None,
) -> Timeline:
    """Turn generated clips into the film's frame arithmetic.

    The shared-anchor trim is applied to every clip whose `chained` is true — including the
    first, if the orchestrator says it was chained from something (a bumper, a previous
    segment). What it is *not* applied to is a `HARD_CUT`: a deliberate discontinuity shares
    no anchor frame with its predecessor, so trimming it would silently drop a real frame of
    content. Same reasoning as QC suppressing the join metric on a hard cut (`docs/04 §3`).
    """
    if not clips:
        raise TimelineError("no clips to assemble")
    items: list[Item] = []
    for clip in clips:
        head = clip.extra_head_trim
        shared = 0
        if trim_shared_frame and clip.chained and clip.role is not ClipRole.HARD_CUT:
            shared = 1
        tail = clip.tail_trim
        if tail and clip.role is ClipRole.END_CARD:
            # An end card's frozen tail is correct (`docs/01 §8`), so a freeze-driven tail trim
            # must not reach it. An explicitly requested trim still would, which is why this
            # only guards the value the freeze metric produces.
            tail = 0
        length = clip.n_frames - head - shared - tail
        if length <= 0:
            raise TimelineError(
                f"{clip.source.name}: trimming {head + shared + tail} frames from "
                f"{clip.n_frames} leaves nothing"
            )
        items.append(
            Item(
                source=clip.source,
                src_in=head + shared,
                length=length,
                role=clip.role,
                is_still=clip.is_still,
                shared_frame_trim=shared,
                label=clip.label,
            )
        )
    return Timeline(items=tuple(items), fps=fps, music=music)


def timeline_from_cuts(
    cuts: Sequence[ClipCut],
    *,
    fps: int = DEFAULT_FPS,
    audio: Path | None = None,
    resolve_length: Callable[[Path], int] | None = None,
) -> Timeline:
    """Convert the contract's `ClipCut` list into a `Timeline`.

    The adapter behind `FilmAssembler.assemble_cuts`. Two conversions are doing real work:

    * **`length is None` means "to the end of the source"**, which has to be resolved to a number
      before anything can be laid out. `resolve_length` decides how: the default decodes and
      counts (`ffmpeg.count_frames`), imported lazily so this module stays ffmpeg-free for the
      fast test tier, and a fake supplies its own so it stays offline. A header-derived count is
      deliberately *not* the default — it is right most of the time, which is what makes it
      dangerous for the one number AC-M1-08 is about.
    * **A still needs an explicit length.** There is nothing to count: `length=None` on an image
      would silently become a one-frame end card, so it is an error instead.

    `ClipCut` carries no role, so every item lands as `BODY`. That is a real limitation of the
    narrow protocol and not a defect here: `role` drives the end card's frozen-tail exemption and
    a caller who needs it should build a `Timeline`.
    """
    if not cuts:
        raise TimelineError("no cuts to assemble")

    def default_resolver(path: Path) -> int:
        from .ffmpeg import count_frames

        return count_frames(path)

    resolver = resolve_length or default_resolver
    items: list[Item] = []
    for cut in cuts:
        if cut.length is None:
            if cut.is_still:
                raise TimelineError(
                    f"{Path(cut.source).name}: a still needs an explicit length; there is no "
                    "frame count to read from an image"
                )
            length = resolver(Path(cut.source)) - cut.src_in
        else:
            length = cut.length
        items.append(
            Item(
                source=Path(cut.source),
                src_in=cut.src_in,
                length=length,
                is_still=cut.is_still,
                # `src_in > 0` on a cut list is the caller's trim, whatever its reason. Recording
                # it as `shared_frame_trim` would claim to know why, and the assembly report
                # distinguishes "we trimmed a duplicated anchor" from "the editor chose frame 70".
                shared_frame_trim=0,
            )
        )
    music = MusicBed(source=Path(audio)) if audio is not None else None
    return Timeline(items=tuple(items), fps=fps, music=music)


def join_frames(timeline: Timeline) -> tuple[int, ...]:
    """Timeline frames that are the *first* frame after a cut.

    Identical to `cut_frames`; named separately because the measurement code reads better
    asking "what is the frame either side of each join" than "what is at each cut".
    """
    return timeline.cut_frames


def describe(timeline: Timeline) -> str:
    """A one-line-per-item table. Printed by the corpus tests as the evidence artefact, so the
    numbers in the report are the numbers the code produced."""
    lines = [
        f"{timeline.total_frames} frames = {timeline.duration_s:.3f}s @ {timeline.fps}fps, "
        f"{len(timeline.items)} items, {len(timeline.cut_frames)} cuts"
    ]
    for item, start in zip(timeline.items, timeline.starts, strict=True):
        lines.append(
            f"  {start:5d}-{start + item.length:5d} "
            f"({start / timeline.fps:7.3f}-{(start + item.length) / timeline.fps:7.3f}s) "
            f"len={item.length:4d} src_in={item.src_in:4d} "
            f"trim={item.shared_frame_trim} {item.role.value:8s} {item.name}"
        )
    return "\n".join(lines)


def total_frames_of(items: Iterable[Item]) -> int:
    return sum(i.length for i in items)
