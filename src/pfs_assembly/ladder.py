"""The encode ladder: one master in, several deliverable renditions out.

Two rules the rungs follow, both of which exist to stop the ladder producing files nobody wants:

* **Never up-scale.** A rung above the master's own resolution is a bigger file with no extra
  detail. A 768P generation (the cheaper MiniMax rung, `docs/02 §1`) must not be delivered as a
  fake 1440p.
* **Height drives the rung, not width.** The master is 16:9 today, but the vertical/square
  output listed as undesigned in `docs/10 §6` will not be, and a width-keyed ladder silently
  mislabels a portrait render.

Bitrates are per-rung constants rather than derived from the master's, because a CRF master has
no meaningful bitrate to scale from — the same visual quality is 6 Mb/s on a static end card and
40 Mb/s on a milk pour.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pfs_contracts.domain import Rendition

from .ffmpeg import probe, run

if TYPE_CHECKING:  # pragma: no cover
    from .encoder import FFmpegEncoder


@dataclass(frozen=True)
class Rung:
    """One ladder step. `label` is what a user sees; `resolution` on the `Rendition` carries
    the pixel dimensions, because "1080p" is ambiguous about width and a delivery URL is not."""

    label: str
    height: int
    bitrate_kbps: int
    maxrate_factor: float = 1.45
    #: `veryfast` on the small rungs: they are bandwidth-bound, not quality-bound, and the
    #: ladder is on the user's clock after the master has already been paid for.
    preset: str = "veryfast"


#: The delivery ladder. 1440p leads because the reference film is a 2560x1440 master and
#: shipping it downscaled would throw away the resolution Hebrew on-screen text needed in the
#: first place (`docs/02 §1`: Hebrew needs 2K).
LADDER: tuple[Rung, ...] = (
    Rung(label="1440p", height=1440, bitrate_kbps=12000, preset="medium"),
    Rung(label="1080p", height=1080, bitrate_kbps=7000, preset="medium"),
    Rung(label="720p", height=720, bitrate_kbps=3500),
    Rung(label="480p", height=480, bitrate_kbps=1400),
)


def rungs_for(height: int, ladder: tuple[Rung, ...] = LADDER) -> tuple[Rung, ...]:
    """The rungs a master of `height` can legitimately produce.

    Pure, so the no-up-scale rule is unit-testable without an encode. A master shorter than
    every rung still gets one — its own height, relabelled — because delivering nothing at all
    because the master was small is worse than delivering one honest rendition.
    """
    usable = tuple(r for r in ladder if r.height <= height)
    if usable:
        return usable
    smallest = min(ladder, key=lambda r: r.height)
    return (Rung(label=f"{height}p", height=height, bitrate_kbps=smallest.bitrate_kbps),)


def encode_ladder(
    master: Path,
    *,
    encoder: FFmpegEncoder | None = None,
    dest_dir: Path | None = None,
    ladder: tuple[Rung, ...] = LADDER,
) -> list[Rendition]:
    """Encode every applicable rung of `master`.

    Rendition files land beside the master by default, named `{stem}_{label}.mp4`, matching
    `docs/03 §2`'s `renders/{render_id}/{rendition}.mp4` layout once a render id is the parent
    directory.
    """
    master = Path(master)
    info = probe(master)
    if not info.has_video:
        raise ValueError(f"{master} has no video stream to build a ladder from")
    out_dir = Path(dest_dir) if dest_dir else master.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = encoder.profile if encoder is not None else None

    renditions: list[Rendition] = []
    for rung in rungs_for(info.height, ladder):
        width = _even(round(info.width * rung.height / info.height))
        dest = out_dir / f"{master.stem}_{rung.label}.mp4"
        args = [
            "-hide_banner",
            "-y",
            "-i",
            str(master),
            "-vf",
            f"scale={width}:{rung.height}:flags=lanczos,setsar=1",
            "-c:v",
            profile.vcodec if profile else "libx264",
            "-b:v",
            f"{rung.bitrate_kbps}k",
            "-maxrate",
            f"{int(rung.bitrate_kbps * rung.maxrate_factor)}k",
            # Two seconds of VBV buffer: enough to absorb a milk-pour spike without letting a
            # whole quiet section bank bits it will never need.
            "-bufsize",
            f"{rung.bitrate_kbps * 2}k",
            "-preset",
            rung.preset,
            "-pix_fmt",
            profile.pix_fmt if profile else "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(dest),
        ]
        run(args, timeout=3600.0)
        renditions.append(
            Rendition(
                resolution=f"{width}x{rung.height}",
                bitrate_kbps=rung.bitrate_kbps,
                codec="h264",
                path=str(dest),
            )
        )
    return renditions


def _even(value: int) -> int:
    """H.264 4:2:0 needs even dimensions; an odd width fails the encode outright."""
    return value if value % 2 == 0 else value + 1
