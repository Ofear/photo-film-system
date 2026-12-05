"""Contact sheets. Always produced, never used to decide anything.

An 8-frame montage across the full clip, stored with the QC report -- for the human in the
escalation path and for the user's regenerate dialog (`docs/04 §2`).

The warning attached to this file matters more than the code: **a frozen tail looks GOOD in
a contact sheet.** A 41%-frozen clip was praised on exactly this basis, because a frozen
frame is a well-composed frame. The sheet is an exhibit for a human, not evidence for a
verdict, and nothing in this package reads it back.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from .decode import DecodedClip, DecodeError
from .thresholds import ANALYSIS_FPS

#: Frames across the clip, per `docs/04 §2`.
SHEET_FRAMES = 8


def render_contact_sheet(
    clip: DecodedClip,
    dest: Path,
    *,
    count: int = SHEET_FRAMES,
    tile_width: int = 320,
) -> Path:
    """Write a horizontal montage of `count` frames spanning the clip.

    Built from the already-decoded analysis frames so no second decode is needed. Greyscale
    is deliberate: the sheet exists to show composition and motion over time, and the
    analysis basis is what the numbers in the report were measured from -- a prettier colour
    sheet would show the human something other than what QC judged.
    """
    indices = clip.still_indices(count)
    if not indices:
        raise DecodeError("no frames to render")
    height, width = clip.frames.shape[1:3]
    scale = tile_width / width
    tile_height = max(1, round(height * scale))

    tiles = [
        Image.fromarray(np.clip(clip.frames[i], 0, 255).astype(np.uint8), mode="L").resize(
            (tile_width, tile_height)
        )
        for i in indices
    ]
    sheet = Image.new("L", (tile_width * len(tiles), tile_height))
    for column, tile in enumerate(tiles):
        sheet.paste(tile, (column * tile_width, 0))
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest)
    return dest


def render_contact_sheet_ffmpeg(
    video: Path,
    dest: Path,
    *,
    count: int = SHEET_FRAMES,
    tile_width: int = 320,
    tile_height: int = 180,
    fps: int = ANALYSIS_FPS,
) -> Path:
    """Full-colour montage straight from the file, for a delivery-quality sheet.

    Kept separate from `render_contact_sheet` so the report path never depends on a second
    decode succeeding.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(video),
            "-vf",
            f"fps={fps},scale={tile_width}:{tile_height},tile={count}x1",
            "-frames:v",
            "1",
            str(dest),
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not dest.exists():
        raise DecodeError(f"contact sheet failed: {proc.stderr.decode('utf-8', 'replace')[:400]}")
    return dest
