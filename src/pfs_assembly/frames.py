"""First/last frame extraction. `extract_last_frame` is the highest-value function here.

Why it is load-bearing (`CLAUDE.md` rule 6): clip N+1's `first_frame` anchor is clip N's real
extracted last frame. Measured on the reference film, that is what turns a 12-point join into a
2.6-3.7 one — the model honours `first_frame` to ~3.5 but lands on `last_frame` only to ~12.3.
Every join in the film is downstream of this function returning the *actual last* frame.

The three ways to get it wrong, and why each is plausible enough to guard against:

1. **The last keyframe.** These generations have a single keyframe, so a keyframe-accurate seek
   lands on frame 0 — the *first* frame returned as the last. Silent, catastrophic, and the
   default behaviour of `-ss <t> -c copy`.
2. **Frame N-2 or N-1.** `-ss duration-epsilon` overshoots or undershoots depending on whether
   the header duration is `n/fps` or the last PTS, which differ by exactly one frame. A
   one-frame-early anchor is invisible in a contact sheet and shifts every chained join.
3. **Nothing at all.** `-sseof` on a file shorter than the tail window writes zero frames, and
   an unchecked call then leaves a stale file from a previous clip in place — the worst case,
   because the anchor is a *plausible* image from the wrong clip.

The approach that avoids all three: decode a tail window to EOF and let `-update 1` overwrite a
single output for every decoded frame. Whatever survives is by construction the final decoded
frame. The write count is read back from ffmpeg's own `frame=` counter and a zero triggers a
widened retry, then a full-file decode.
"""

from __future__ import annotations

import re
from pathlib import Path

from .ffmpeg import FFmpegError, run

#: Tail windows tried in order, in seconds. The first is one second because these clips are
#: 4-15 s at 24 fps, so it is ~24 frames of decode instead of ~200; the widening steps exist
#: for clips shorter than the window and for containers whose EOF seek lands badly.
_TAIL_WINDOWS_S = (1.0, 4.0)

_FRAME = re.compile(r"frame=\s*(\d+)")

#: PNG, not JPEG. The anchor is re-sent to the model as `first_frame`; a JPEG round trip adds
#: block artefacts to the one image the model is measured against.
_STILL_ARGS = ("-update", "1", "-frames:v", "1", "-pix_fmt", "rgb24")


def _frames_written(stderr: str) -> int:
    counts = _FRAME.findall(stderr.replace("\r", "\n"))
    return int(counts[-1]) if counts else 0


def extract_first_frame(video: Path, dest: Path) -> Path:
    """Write the first decoded frame of `video` to `dest`.

    No seek at all. `-ss 0` would be a no-op here but a seek of any kind on a single-keyframe
    file is an invitation to the class of bug documented above, so there is none.
    """
    video, dest = Path(video), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-hide_banner",
            "-y",
            "-i",
            str(video),
            "-map",
            "0:v:0",
            *_STILL_ARGS,
            str(dest),
        ]
    )
    if not dest.exists() or dest.stat().st_size == 0:
        raise FFmpegError(["extract_first_frame", str(video)], 0, "no frame written")
    return dest


def extract_last_frame(video: Path, dest: Path) -> Path:
    """Write the **actual last** decoded frame of `video` to `dest`.

    Decodes a tail window to EOF with `-update 1`, so the surviving image is the final decoded
    frame by construction rather than by arithmetic on a rounded duration. Verified against a
    full-file decode of the same clip: byte-identical output.
    """
    video, dest = Path(video), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # A stale file from a previous clip is the failure this removes: if every pass below
    # writes zero frames, the caller must get an exception, not last time's anchor.
    dest.unlink(missing_ok=True)

    attempts: list[tuple[str, int]] = []
    for window in _TAIL_WINDOWS_S:
        stderr = run(
            [
                "-hide_banner",
                "-y",
                "-sseof",
                f"-{window}",
                "-i",
                str(video),
                "-map",
                "0:v:0",
                "-update",
                "1",
                "-pix_fmt",
                "rgb24",
                str(dest),
            ]
        ).stderr
        written = _frames_written(stderr)
        attempts.append((f"-sseof -{window}", written))
        if written > 0 and dest.exists() and dest.stat().st_size > 0:
            return dest

    # Full decode: slowest and always correct. Reached for clips shorter than the widest tail
    # window, and for any container whose EOF seek yields nothing.
    stderr = run(
        [
            "-hide_banner",
            "-y",
            "-i",
            str(video),
            "-map",
            "0:v:0",
            "-update",
            "1",
            "-pix_fmt",
            "rgb24",
            str(dest),
        ]
    ).stderr
    written = _frames_written(stderr)
    attempts.append(("full decode", written))
    if written > 0 and dest.exists() and dest.stat().st_size > 0:
        return dest
    raise FFmpegError(
        ["extract_last_frame", str(video)],
        0,
        f"every pass wrote zero frames: {attempts}",
    )


def extract_frame_at(video: Path, dest: Path, *, index: int, fps: float) -> Path:
    """Write frame `index` (0-based) of `video` to `dest`.

    Used by the join-repair estimator, which needs B's opening frames rather than only its
    first. Selects on the decoded frame number (`select=eq(n,index)`) instead of seeking by
    time: `n` is the frame ordinal, so there is no rounding between a timestamp and a frame,
    and no dependence on the container's idea of duration. `fps` is accepted only to bound the
    decode with `-t`, never to compute the target frame.
    """
    video, dest = Path(video), Path(dest)
    if index < 0:
        raise ValueError(f"index must be >= 0, got {index}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    args = ["-hide_banner", "-y"]
    if fps > 0:
        # One extra second of slack so a slightly-off fps cannot cut the target frame off.
        args += ["-t", f"{(index + 1) / fps + 1.0:.3f}"]
    args += [
        "-i",
        str(video),
        "-map",
        "0:v:0",
        "-vf",
        f"select=eq(n\\,{index})",
        "-vsync",
        "0",
        *_STILL_ARGS,
        str(dest),
    ]
    run(args)
    if not dest.exists() or dest.stat().st_size == 0:
        raise FFmpegError(["extract_frame_at", str(video)], 0, f"no frame at index {index}")
    return dest
