"""The ONE place this package resolves an ffmpeg binary, and the only place it shells out.

Why this module exists at all, rather than `subprocess.run(["ffmpeg", ...])` at each call site:

The system ffmpeg on the reference machine is **4.3 with no working H.264 encoder** — `libx264`
is absent and `libopenh264` fails to initialise at any frame size (verified at 64x64 and
320x240, zero-byte output). Assembly *must* re-encode, because `-c copy` cannot trim these
single-keyframe generations (`docs/01 §8`), so assembly is impossible on the system binary.
`imageio-ffmpeg` is a declared dependency and ships **ffmpeg 7.0.2 with libx264**.

A module that shells out to bare `ffmpeg` therefore works on any developer machine with a full
build and fails here. Routing every call through `run()` makes that failure impossible to
reintroduce by accident: there is exactly one string to get wrong.

`probe()` deliberately does **not** use `ffprobe`. `imageio-ffmpeg` ships no `ffprobe`, so
depending on one would put the PATH lookup back — the exact thing this module removes.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

#: Default wall-clock ceiling for one ffmpeg invocation. A full-film encode is passed a
#: larger one explicitly; the default protects the many short calls (frame extraction,
#: probing) from hanging a worker forever.
DEFAULT_TIMEOUT_S = 600.0


class FFmpegUnavailable(RuntimeError):
    """Raised when no usable ffmpeg binary can be resolved.

    Callers in the fast test tier catch this and skip; production treats it as fatal, because
    an assembly worker without an encoder cannot do its job at all.
    """


class FFmpegError(RuntimeError):
    """A non-zero ffmpeg exit. Carries the tail of stderr, which is where the reason lives."""

    def __init__(self, args: list[str], returncode: int, stderr: str) -> None:
        self.args_used = args
        self.returncode = returncode
        self.stderr = stderr
        tail = "\n".join(stderr.strip().splitlines()[-12:])
        super().__init__(f"ffmpeg exited {returncode}\n  args: {' '.join(args)}\n{tail}")


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    """Absolute path to the ffmpeg this package uses.

    `imageio_ffmpeg.get_ffmpeg_exe()` first and always. It honours `IMAGEIO_FFMPEG_EXE`
    itself, so an operator can still point at a known-good system build; what they cannot do
    is get the broken 4.3 by accident.
    """
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise FFmpegUnavailable(
            "imageio-ffmpeg is not installed; it is what supplies the H.264 encoder "
            "(see pyproject 'sections' extra)"
        ) from exc
    try:
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise FFmpegUnavailable(f"imageio-ffmpeg could not supply a binary: {exc}") from exc
    if not Path(exe).exists() and shutil.which(exe) is None:
        raise FFmpegUnavailable(f"resolved ffmpeg does not exist: {exe}")
    return exe


def ffmpeg_available() -> bool:
    """Whether assembly can run here at all. Used to *skip* tests, never to soften a failure."""
    try:
        ffmpeg_exe()
    except FFmpegUnavailable:
        return False
    return True


@lru_cache(maxsize=1)
def ffmpeg_version() -> str:
    """The resolved binary's version line, for the report and for telemetry attributes."""
    out = run(["-version"], check=True).stdout
    return out.splitlines()[0] if out else "unknown"


@lru_cache(maxsize=1)
def _encoders() -> frozenset[str]:
    out = run(["-hide_banner", "-encoders"], check=False).stdout
    return frozenset(re.findall(r"^\s*[A-Z.]{6}\s+(\S+)", out, re.MULTILINE))


def has_encoder(name: str) -> bool:
    """Whether the resolved binary can encode `name` (e.g. `libx264`).

    Presence in `-encoders` is necessary but not sufficient — `libopenh264` is listed on the
    system 4.3 and still fails to initialise. This is why the ladder pins `libx264` rather
    than probing for "some H.264 encoder".
    """
    return name in _encoders()


def run(
    args: list[str],
    *,
    check: bool = True,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """Invoke the resolved ffmpeg with `args`.

    `-nostdin` is not optional: without it a worker's ffmpeg steals the parent's stdin and a
    batch run stops on the first prompt.
    """
    argv = [ffmpeg_exe(), "-nostdin", *args]
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        raise FFmpegError(argv[1:], proc.returncode, proc.stderr)
    return proc


_DURATION = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
_VIDEO = re.compile(
    r"Stream #\d+:\d+.*?: Video:\s*(?P<codec>[\w.]+).*?,\s*(?P<w>\d{2,5})x(?P<h>\d{2,5})"
)
_FPS = re.compile(r"(?P<fps>\d+(?:\.\d+)?)\s+fps")
_TBR = re.compile(r"(?P<tbr>\d+(?:\.\d+)?)k?\s+tbr")
_AUDIO = re.compile(
    r"Stream #\d+:\d+.*?: Audio:\s*(?P<codec>[\w.]+).*?,"
    r"\s*(?P<rate>\d+)\s*Hz,\s*(?P<layout>[\w.() ]+?),"
)
_FRAME = re.compile(r"frame=\s*(\d+)")


@dataclass(frozen=True)
class MediaInfo:
    """What assembly needs to know about one input, read from `ffmpeg -i`.

    `n_frames` is *derived* (`round(duration * fps)`) and therefore approximate to ±1 on a
    file whose header duration is rounded. Anywhere a frame count is load-bearing — every
    trim, every cut point — use `count_frames()`, which decodes and counts. The distinction
    is kept in the type rather than in a comment at one call site because an off-by-one here
    is exactly the 1-frame stall this section exists to eliminate.
    """

    path: Path
    duration_s: float
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_codec: str = ""
    has_audio: bool = False
    audio_codec: str = ""
    sample_rate: int = 0
    channel_layout: str = ""

    @property
    def has_video(self) -> bool:
        return self.width > 0 and self.height > 0

    @property
    def n_frames_approx(self) -> int:
        return round(self.duration_s * self.fps) if self.fps else 0


def probe(path: Path) -> MediaInfo:
    """Read stream metadata by parsing `ffmpeg -i`'s stderr.

    ffmpeg exits non-zero here ("At least one output file must be specified") — that is
    expected, so `check=False`; the metadata is on stderr regardless.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    err = run(["-hide_banner", "-i", str(path)], check=False).stderr
    if "Invalid data found" in err or "moov atom not found" in err:
        raise FFmpegError(["-i", str(path)], 1, err)

    duration = 0.0
    if m := _DURATION.search(err):
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))

    width = height = 0
    fps = 0.0
    vcodec = ""
    if m := _VIDEO.search(err):
        vcodec = m.group("codec")
        width, height = int(m.group("w")), int(m.group("h"))
        line = err[m.start() : err.find("\n", m.start())]
        if f := _FPS.search(line):
            fps = float(f.group("fps"))
        elif t := _TBR.search(line):
            fps = float(t.group("tbr"))

    has_audio = False
    acodec = layout = ""
    rate = 0
    if m := _AUDIO.search(err):
        has_audio = True
        acodec = m.group("codec")
        rate = int(m.group("rate"))
        layout = m.group("layout").strip()

    return MediaInfo(
        path=path,
        duration_s=duration,
        width=width,
        height=height,
        fps=fps,
        video_codec=vcodec,
        has_audio=has_audio,
        audio_codec=acodec,
        sample_rate=rate,
        channel_layout=layout,
    )


def count_frames(path: Path) -> int:
    """Exact video frame count, by decoding.

    Decodes to a 32x18 null sink so the cost is decode-bound rather than scale-bound, then
    reads ffmpeg's own `frame=` counter. There is no cheaper exact answer available from this
    binary: stream-copy to a null muxer prints no frame counter at all (verified on ffmpeg
    7.0.2), and the header duration is only printed to 10 ms — a quarter of a frame at 24 fps.
    """
    err = run(
        [
            "-hide_banner",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-vf",
            "scale=32:18",
            "-f",
            "null",
            "-",
        ]
    ).stderr
    counts = _FRAME.findall(err.replace("\r", "\n"))
    if not counts:
        raise FFmpegError(["count_frames", str(path)], 0, err)
    return int(counts[-1])
