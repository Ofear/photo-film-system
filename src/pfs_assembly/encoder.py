"""`FFmpegEncoder` — the real `Encoder`, plus the full-timeline assembly it exists for.

Two APIs on purpose:

* `concat` / `ladder` / `extract_last_frame` / `extract_first_frame` satisfy the frozen
  `Encoder` protocol (`pfs_contracts.protocols`), so any section can hold one without knowing
  this package exists.
* `assemble(timeline, ...)` is the richer native entry point. `concat`'s signature — `list[Path]`,
  one optional audio path — cannot express a per-item trim, so a caller reaching only for it
  *cannot ask for the shared-frame trim* and therefore cannot get a stall-free film. `concat`
  still does not silently trim: a protocol method that quietly edits its input is worse than a
  limited one.

That gap was filed as `docs/ccr/assembly-encoder-cannot-express-a-trim.md` and **accepted**, as a
separate protocol rather than a fifth `Encoder` method — `Encoder` is `runtime_checkable`, so
adding a member breaks `isinstance` for every existing implementation even with a body (AC-C-08).
So there is a third API here: `assemble_cuts` satisfies `FilmAssembler` and is a thin adapter over
`assemble`. Its name is not `assemble` on purpose; see its docstring.

Everything re-encodes. `-c copy` will not trim these single-keyframe generations (`docs/01 §8`),
and the encode is what the bundled ffmpeg 7.0.2 is here for.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pfs_contracts.domain import Rendition
from pfs_contracts.domain.values import ClipCut

from . import audio as audio_mod
from .audio import AmbiencePlan, plan_ambience
from .ffmpeg import MediaInfo, ffmpeg_version, has_encoder, probe, run
from .frames import extract_first_frame, extract_last_frame
from .repair import repair_filter
from .timeline import Item, MusicBed, Timeline, TimelineError, timeline_from_cuts

#: A film-length encode is minutes of CPU on a 2.5K master, so the per-call default ceiling
#: does not apply to it.
ASSEMBLE_TIMEOUT_S = 7200.0


@dataclass(frozen=True)
class EncodeProfile:
    """How the master is encoded.

    `libx264` is pinned by name rather than asking for "an H.264 encoder". The system ffmpeg
    4.3 on the reference machine *lists* `libopenh264` and then fails to initialise it at any
    frame size, producing a zero-byte file with a zero exit code in some configurations — so
    "an encoder is present" is not a usable test and the name is the contract.
    """

    width: int = 2560
    height: int = 1440
    fps: int = 24
    vcodec: str = "libx264"
    crf: int = 18
    preset: str = "medium"
    pix_fmt: str = "yuv420p"
    acodec: str = "aac"
    audio_bitrate: str = "192k"
    #: `+faststart` moves the index to the head so the delivered file starts playing before it
    #: has finished downloading. Cheap, and invisible until a user streams a 2.5K master.
    movflags: str = "+faststart"
    extra_args: tuple[str, ...] = ()

    @property
    def size(self) -> str:
        return f"{self.width}x{self.height}"


@dataclass(frozen=True)
class AssemblyResult:
    """What one assembly produced, with the numbers to judge it by."""

    master: Path
    timeline: Timeline
    profile: EncodeProfile
    ambience: AmbiencePlan | None
    frames_written: int
    ffmpeg_version: str
    filtergraph: str

    @property
    def expected_frames(self) -> int:
        return self.timeline.total_frames

    @property
    def frame_delta(self) -> int:
        """Written minus expected. Non-zero means the render did not match the arithmetic, and
        the cut points are therefore not where the timeline says — so this is checked on every
        assembly rather than only in tests."""
        return self.frames_written - self.expected_frames


class FFmpegEncoder:
    """The real encoder. Structurally an `Encoder`; verified with `isinstance` in the suite,
    because a `runtime_checkable` Protocol reports a missing method as a plain False rather
    than as an error at definition time."""

    def __init__(
        self,
        profile: EncodeProfile | None = None,
        *,
        target_lufs: float = audio_mod.DEFAULT_TARGET_LUFS,
        normalize_ambience: bool = True,
    ) -> None:
        self.profile = profile or EncodeProfile()
        self.target_lufs = target_lufs
        self.normalize_ambience = normalize_ambience

    # ---------------------------------------------------------------- Encoder protocol

    def concat(self, clips: list[Path], audio: Path | None, dest: Path) -> Path:
        """Join whole clips in order, re-encoding, and lay `audio` under them if given.

        Contract behaviour, deliberately literal: no trims, no ambience normalization. Use
        `assemble` for a film.
        """
        if not clips:
            raise TimelineError("concat needs at least one clip")
        items: list[Item] = []
        for path in clips:
            info = probe(Path(path))
            frames = info.n_frames_approx or 1
            items.append(Item(source=Path(path), src_in=0, length=frames))
        music = MusicBed(source=Path(audio), gain_db=0.0, duck_db=0.0) if audio else None
        timeline = Timeline(items=tuple(items), fps=self.profile.fps, music=music)
        return self.assemble(timeline, dest, normalize_ambience=False).master

    def ladder(self, master: Path) -> list[Rendition]:
        from .ladder import encode_ladder

        return encode_ladder(master, encoder=self)

    def extract_last_frame(self, video: Path, dest: Path) -> Path:
        return extract_last_frame(video, dest)

    def extract_first_frame(self, video: Path, dest: Path) -> Path:
        return extract_first_frame(video, dest)

    # ---------------------------------------------------------------- FilmAssembler protocol

    def assemble_cuts(
        self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int
    ) -> Path:
        """Satisfies `FilmAssembler`: render a frame-accurate cut list.

        A thin adapter over `assemble`, and deliberately thin — it converts and delegates, so
        there is one implementation of the cut arithmetic rather than two that can drift. The
        protocol is the narrow door; `assemble(Timeline, ...)` stays the native entry point and
        is the only one that can express roles, per-item join repair, or a music bed's offset.

        Named `assemble_cuts` by the contract rather than `assemble`, which matters more than it
        looks: `FilmAssembler` is a structural Protocol, so had it claimed the name `assemble`,
        this class would have satisfied `isinstance` on a method with a completely different
        signature — a silent false positive at exactly the Wave 3 swap the protocol exists to
        protect. Ruling recorded in `docs/ccr/assembly-encoder-cannot-express-a-trim.md`.
        """
        if not cuts:
            raise TimelineError("assemble_cuts needs at least one cut")
        return self.assemble(
            timeline_from_cuts(cuts, fps=fps, audio=audio), dest
        ).master

    # ---------------------------------------------------------------- assembly

    def assemble(
        self,
        timeline: Timeline,
        dest: Path,
        *,
        normalize_ambience: bool | None = None,
        profile: EncodeProfile | None = None,
        timeout_s: float = ASSEMBLE_TIMEOUT_S,
    ) -> AssemblyResult:
        """Render `timeline` to `dest` as a single re-encoded master.

        One ffmpeg invocation for the whole film, not a per-clip pass plus a concat: an
        intermediate generation would be re-encoded twice, and a concat *demuxer* pass would
        need every intermediate to share a timebase exactly — which is how a one-frame drift
        gets into a film that measured correctly per clip.
        """
        profile = profile or self.profile
        if not has_encoder(profile.vcodec):
            raise RuntimeError(
                f"the resolved ffmpeg has no {profile.vcodec}. This is the documented failure "
                "of the system 4.3 build; the bundled imageio-ffmpeg 7.0.2 has it."
            )
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        normalize = self.normalize_ambience if normalize_ambience is None else normalize_ambience

        infos = [probe(item.source) for item in timeline.items]
        _check_sources(timeline, infos)

        ambience: AmbiencePlan | None = None
        if normalize:
            ambience = plan_ambience(
                audio_mod.measure_timeline_ambience(timeline), target_lufs=self.target_lufs
            )
        gains = ambience.gains_db if ambience else tuple(0.0 for _ in timeline.items)

        inputs, graph, vout, aout = self._build_graph(timeline, infos, gains, profile)
        args = [
            "-hide_banner",
            "-y",
            *inputs,
            "-filter_complex",
            graph,
            "-map",
            f"[{vout}]",
            "-map",
            f"[{aout}]",
            "-c:v",
            profile.vcodec,
            "-crf",
            str(profile.crf),
            "-preset",
            profile.preset,
            "-pix_fmt",
            profile.pix_fmt,
            "-r",
            str(profile.fps),
            "-c:a",
            profile.acodec,
            "-b:a",
            profile.audio_bitrate,
            "-movflags",
            profile.movflags,
            *profile.extra_args,
            str(dest),
        ]
        run(args, timeout=timeout_s)
        from .ffmpeg import count_frames

        written = count_frames(dest)
        result = AssemblyResult(
            master=dest,
            timeline=timeline,
            profile=profile,
            ambience=ambience,
            frames_written=written,
            ffmpeg_version=ffmpeg_version(),
            filtergraph=graph,
        )
        if result.frame_delta:
            raise TimelineError(
                f"rendered {written} frames, timeline says {timeline.total_frames} "
                f"(delta {result.frame_delta}); cut points would not match the plan"
            )
        return result

    # ---------------------------------------------------------------- graph construction

    def _build_graph(
        self,
        timeline: Timeline,
        infos: Sequence[MediaInfo],
        gains: Sequence[float],
        profile: EncodeProfile,
    ) -> tuple[list[str], str, str, str]:
        inputs: list[str] = []
        chains: list[str] = []
        vlabels: list[str] = []
        alabels: list[str] = []

        for idx, (item, info) in enumerate(zip(timeline.items, infos, strict=True)):
            if item.is_still:
                inputs += [
                    "-loop",
                    "1",
                    "-framerate",
                    str(timeline.fps),
                    "-t",
                    f"{item.length / timeline.fps:.6f}",
                    "-i",
                    str(item.source),
                ]
            else:
                inputs += ["-i", str(item.source)]
            v, a = f"v{idx}", f"a{idx}"
            chains.append(_item_video_chain(item, timeline.fps, profile, idx, v))
            chains.append(
                audio_mod.item_audio_chain(
                    input_index=idx,
                    src_in=item.src_in,
                    length=item.length,
                    fps=timeline.fps,
                    gain_db=gains[idx],
                    has_audio=info.has_audio and not item.is_still,
                    label=a,
                )
            )
            vlabels.append(v)
            alabels.append(a)

        pairs = "".join(f"[{v}][{a}]" for v, a in zip(vlabels, alabels, strict=True))
        chains.append(f"{pairs}concat=n={len(vlabels)}:v=1:a=1[vfilm][afilm]")

        vout, aout = "vfilm", "afilm"
        if timeline.music is not None:
            music_index = len(timeline.items)
            inputs += ["-i", str(timeline.music.source)]
            chains.append(
                audio_mod.music_chain(
                    timeline.music,
                    input_index=music_index,
                    fps=timeline.fps,
                    total_frames=timeline.total_frames,
                    label="bed",
                )
            )
            chains.append(
                audio_mod.mix_chain(
                    ambience="afilm",
                    music="bed",
                    duck_db=timeline.music.duck_db,
                    out="amixed",
                    total_frames=timeline.total_frames,
                    fps=timeline.fps,
                )
            )
            aout = "amixed"
        return inputs, ";".join(chains), vout, aout


def _item_video_chain(
    item: Item, fps: int, profile: EncodeProfile, input_index: int, label: str
) -> str:
    """Filtergraph for one item's video, ending in `[label]`.

    Filter order is load-bearing and was chosen rather than accreted:

    1. `fps` **before** `trim`, so `trim`'s `start_frame`/`end_frame` count *timeline* frames.
       Trimming first and converting after would change the item's length whenever a source's
       rate differs from the film's, which is the one thing that must never happen silently.
    2. `trim` by frame number, never by time. `start=<seconds>` on a 24 fps source is a
       rounding argument; `start_frame` is an integer.
    3. `scale`+`pad` with `force_original_aspect_ratio=decrease`, so a 1280x720 bumper is
       pillarboxed into the 2.5K master instead of being stretched.
    4. `setsar=1` last. Mismatched sample aspect ratios make `concat` fail outright, which is
       the good case; the bad case is a source whose SAR is 1:1 by accident and matches until
       one input does not.
    """
    end = item.length if item.is_still else item.src_out
    start = 0 if item.is_still else item.src_in
    parts = [
        f"[{input_index}:v]fps={fps}",
        f"trim=start_frame={start}:end_frame={end}",
        "setpts=PTS-STARTPTS",
        f"scale={profile.width}:{profile.height}:force_original_aspect_ratio=decrease",
        f"pad={profile.width}:{profile.height}:(ow-iw)/2:(oh-ih)/2",
        "setsar=1",
    ]
    # After `setpts`, `t` restarts at 0 for this item, which is what the repair ramp's decay is
    # expressed against. Placed after scale/pad so the crop-and-rescale works at master
    # resolution and a 720p source is not zoomed twice.
    if item.repair is not None and (
        fragment := repair_filter(item.repair, width=profile.width, height=profile.height)
    ):
        parts.append(fragment)
    parts.append(f"format={profile.pix_fmt}")
    return ",".join(parts) + f"[{label}]"


def _check_sources(timeline: Timeline, infos: Sequence[MediaInfo]) -> None:
    """Fail before spending an encode on an impossible timeline.

    The interesting check is the fps one. `trim` counts frames after the `fps` filter, so a
    source at a different rate still renders the right *length* — but its `src_in` no longer
    refers to the frame the caller counted, so a shared-anchor trim of "one frame" could remove
    a different frame than the duplicated one. That is worth an explicit error rather than a
    film with a stall the numbers say is absent.
    """
    for item, info in zip(timeline.items, infos, strict=True):
        if item.is_still:
            continue
        if not info.has_video:
            raise TimelineError(f"{item.source} has no video stream")
        if info.fps and abs(info.fps - timeline.fps) > 0.01:
            raise TimelineError(
                f"{item.source.name} is {info.fps} fps but the timeline is {timeline.fps} fps; "
                "frame-indexed trims would not refer to the frames they were counted from"
            )


@dataclass
class AssemblyRequest:
    """Convenience bundle for the orchestrator's assembly step.

    Exists so the step has one thing to persist and one thing to replay. Kept a plain
    dataclass rather than a contract type: it is this package's own input shape, and inventing
    a shared type for it would be exactly the cross-section coupling the protocol forbids.
    """

    timeline: Timeline
    dest: Path
    profile: EncodeProfile = field(default_factory=EncodeProfile)
    normalize_ambience: bool = True
    make_ladder: bool = True
    make_thumbnails: bool = True
    export_project: bool = True
