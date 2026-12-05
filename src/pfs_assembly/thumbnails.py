"""Poster frames and contact sheets for the delivered film.

Distinct from QC's contact sheet (`docs/04 §6`), which exists to *judge* one clip. These exist
to *represent* a finished film in a gallery, a share card, and an email — so the selection rule
is different: QC wants evenly spaced samples including the bad ones, delivery wants a frame that
is not black, not motion-blurred mid-occluder, and not the end card.

The default poster position is expressed as a fraction of the film rather than a timestamp
because films differ in length; 0.12 lands after a bumper and inside the first real scene on the
reference film's shape, and is overridable per project.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pfs_contracts.domain import ClipRole

from .ffmpeg import probe, run
from .timeline import Timeline

#: Where the poster is taken from, as a fraction of the film's duration.
DEFAULT_POSTER_POSITION = 0.12

#: Contact sheet geometry. 4x3 at 480 px wide reads at email size and stays under ~250 KB.
SHEET_COLUMNS = 4
SHEET_ROWS = 3
SHEET_TILE_WIDTH = 480


@dataclass(frozen=True)
class Thumbnails:
    poster: Path
    sheet: Path | None = None
    sizes: tuple[Path, ...] = ()


def poster_frame(
    video: Path,
    dest: Path,
    *,
    at_s: float | None = None,
    position: float = DEFAULT_POSTER_POSITION,
) -> Path:
    """Write one representative frame of `video` to `dest`.

    Seeks with `-ss` *before* `-i` (fast, keyframe-accurate) and that is fine here in a way it
    would not be for an anchor: a poster frame needs to be representative, not exact, and this
    is a re-encoded master with regular keyframes rather than a single-keyframe generation. The
    anchor path is `frames.extract_last_frame`, and the two must not be confused — which is why
    they are in different modules with different docstrings.
    """
    video, dest = Path(video), Path(dest)
    info = probe(video)
    when = at_s if at_s is not None else max(0.0, info.duration_s * position)
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-hide_banner",
            "-y",
            "-ss",
            f"{when:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(dest),
        ]
    )
    return dest


def poster_position_for(timeline: Timeline) -> float:
    """Timestamp of a frame worth using as a poster, chosen from the timeline's structure.

    Picks the middle of the longest `BODY` item: the longest body clip is the one with the most
    settled composition, and the middle of it avoids both the incoming occluder and the landing.
    Falls back to a fraction of the film when a timeline is all end cards and hard cuts.
    """
    bodies = [
        (item, start)
        for item, start in zip(timeline.items, timeline.starts, strict=True)
        if item.role is ClipRole.BODY
    ]
    if not bodies:
        return timeline.duration_s * DEFAULT_POSTER_POSITION
    item, start = max(bodies, key=lambda pair: pair[0].length)
    return (start + item.length / 2) / timeline.fps


def contact_sheet(
    video: Path,
    dest: Path,
    *,
    columns: int = SHEET_COLUMNS,
    rows: int = SHEET_ROWS,
    tile_width: int = SHEET_TILE_WIDTH,
) -> Path:
    """Write a `columns` x `rows` grid of evenly spaced frames.

    Sampling is by `fps=<n/duration>` rather than by `select='not(mod(n,k))'`: the modulo form
    needs the exact frame count and silently produces a short sheet when it is off by one,
    while a computed output rate always fills the grid.
    """
    video, dest = Path(video), Path(dest)
    info = probe(video)
    tiles = columns * rows
    if info.duration_s <= 0:
        raise ValueError(f"{video} has no duration to sample")
    rate = tiles / info.duration_s
    height = _even(round(tile_width * info.height / max(1, info.width)))
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-hide_banner",
            "-y",
            "-i",
            str(video),
            "-vf",
            f"fps={rate:.6f},scale={tile_width}:{height},tile={columns}x{rows}",
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(dest),
        ]
    )
    return dest


def thumbnail_sizes(
    poster: Path, dest_dir: Path, *, widths: tuple[int, ...] = (320, 640, 1280)
) -> tuple[Path, ...]:
    """Downscale one poster into the sizes the web app needs."""
    poster, dest_dir = Path(poster), Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for width in widths:
        dest = dest_dir / f"{poster.stem}_{width}.jpg"
        run(
            [
                "-hide_banner",
                "-y",
                "-i",
                str(poster),
                "-vf",
                f"scale={width}:-2:flags=lanczos",
                "-q:v",
                "3",
                str(dest),
            ]
        )
        out.append(dest)
    return tuple(out)


def make_thumbnails(
    video: Path,
    dest_dir: Path,
    *,
    timeline: Timeline | None = None,
    widths: tuple[int, ...] = (320, 640, 1280),
) -> Thumbnails:
    video, dest_dir = Path(video), Path(dest_dir)
    at = poster_position_for(timeline) if timeline is not None else None
    poster = poster_frame(video, dest_dir / f"{video.stem}_poster.jpg", at_s=at)
    sheet = contact_sheet(video, dest_dir / f"{video.stem}_sheet.jpg")
    return Thumbnails(
        poster=poster, sheet=sheet, sizes=thumbnail_sizes(poster, dest_dir, widths=widths)
    )


def _even(value: int) -> int:
    return max(2, value if value % 2 == 0 else value + 1)
