"""One call from a timeline to everything the user receives.

Stage ⑫ in `docs/01 §1`: *encode ladder, thumbnail, share link, editor-project export*. The share
link is not here — signed URLs belong to the API section (`docs/08 §3`, S9), and generating one
here would put tenant-scoped credentials in the media worker.

The output layout follows `docs/03 §2` so the storage keys are the file names:

    renders/{render_id}/master.mp4
    renders/{render_id}/master_1440p.mp4 …
    renders/{render_id}/master_poster.jpg
    export/{render_id}/project.kdenlive
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pfs_contracts.domain import Rendition

from .encoder import AssemblyResult, EncodeProfile, FFmpegEncoder
from .kdenlive import write_project
from .ladder import encode_ladder
from .thumbnails import Thumbnails, make_thumbnails
from .timeline import Timeline


@dataclass(frozen=True)
class Delivery:
    """Everything one render produced."""

    render_id: str
    assembly: AssemblyResult
    renditions: tuple[Rendition, ...] = ()
    thumbnails: Thumbnails | None = None
    project: Path | None = None

    @property
    def master(self) -> Path:
        return self.assembly.master

    @property
    def report(self) -> str:
        lines = [
            f"render {self.render_id}: {self.assembly.frames_written} frames "
            f"({self.assembly.timeline.duration_s:.3f}s), "
            f"{len(self.assembly.timeline.cut_frames)} cuts, ffmpeg {self.assembly.ffmpeg_version}"
        ]
        if self.assembly.ambience is not None:
            amb = self.assembly.ambience
            lines.append(
                f"  ambience: max step {amb.max_step_before_lu:.1f} LU -> "
                f"{amb.max_step_after_lu:.1f} LU "
                f"(audible jumps {amb.audible_jumps_before} -> {amb.audible_jumps_after}, "
                f"{len(amb.clamped)} clamped)"
            )
        for rendition in self.renditions:
            lines.append(f"  {rendition.resolution} @ {rendition.bitrate_kbps}k {rendition.path}")
        if self.project is not None:
            lines.append(f"  project: {self.project}")
        return "\n".join(lines)


def deliver(
    timeline: Timeline,
    out_dir: Path,
    *,
    render_id: str = "render",
    encoder: FFmpegEncoder | None = None,
    profile: EncodeProfile | None = None,
    make_ladder: bool = True,
    make_thumbs: bool = True,
    export_project: bool = True,
) -> Delivery:
    """Assemble, then produce every derived artefact.

    Order is deliberate: the master first and alone. Every derived artefact is a pure function of
    it, so a failure in the ladder or the thumbnailer leaves a complete, correct film on disk
    rather than a half-render — and the step can be retried without paying for the master again.
    """
    if encoder is None:
        encoder = FFmpegEncoder(profile)
    out_dir = Path(out_dir)
    renders = out_dir / "renders" / render_id
    exports = out_dir / "export" / render_id
    renders.mkdir(parents=True, exist_ok=True)

    assembly = encoder.assemble(timeline, renders / "master.mp4", profile=profile)

    renditions: tuple[Rendition, ...] = ()
    if make_ladder:
        renditions = tuple(encode_ladder(assembly.master, encoder=encoder, dest_dir=renders))

    thumbs = make_thumbnails(assembly.master, renders, timeline=timeline) if make_thumbs else None

    project: Path | None = None
    if export_project:
        exports.mkdir(parents=True, exist_ok=True)
        project = write_project(
            timeline,
            exports / "project.kdenlive",
            width=assembly.profile.width,
            height=assembly.profile.height,
            project_name=render_id,
        )

    return Delivery(
        render_id=render_id,
        assembly=assembly,
        renditions=renditions,
        thumbnails=thumbs,
        project=project,
    )
