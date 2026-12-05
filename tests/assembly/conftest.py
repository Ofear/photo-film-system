"""Shared fixtures for the assembly suite. Follows `tests/qc/conftest.py`'s two-tier pattern.

* **default (unmarked)** — fast. Mostly pure arithmetic over timelines, gains and filtergraph
  strings. Where a real container is genuinely the thing under test (frame extraction, the
  splice itself) it builds a 128x72 twelve-frame clip with the bundled ffmpeg, and skips if
  even that is unavailable. No corpus, ever.
* **`fixtures`** — decodes the real 244 MB corpus and the hand-assembled
  `Dairyco-2026.kdenlive`. Skips rather than fails when either the corpus or ffmpeg is missing.

The counter clip is the important helper. Its frames have strictly increasing luma, so a test
can say *which* frame came back rather than only that a frame came back — which is the whole
question for `extract_last_frame`, where returning frame 0 or frame N-2 instead of frame N-1 is
both plausible and invisible.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from pfs_assembly.ffmpeg import ffmpeg_available, run
from pfs_assembly.timeline import ClipInput, Timeline, plan_timeline

#: Where the corpus lives. Overridable so the suite is not tied to one machine, exactly as
#: `tests/qc/conftest.py` does it.
CORPUS = Path(
    os.environ.get(
        "PFS_FIXTURES",
        Path(__file__).resolve().parents[2] / "corpus",
    )
)

#: The hand assembly. This file, not an mp4, is the ground truth for the cut points: it holds the
#: editorial decisions (which frames of which clip, in which order) that the finished film is a
#: render of.
REFERENCE_PROJECT = CORPUS / "Dairyco-2026.kdenlive"
MUSIC = CORPUS / "Sia - Unstoppable (Official Audio).mp3"

corpus_available = CORPUS.is_dir() and REFERENCE_PROJECT.is_file() and ffmpeg_available()


def pytest_configure(config: pytest.Config) -> None:
    """Register the tier marker here rather than in `pyproject.toml`, which S8 does not own.

    It is registered centrally too, but a section that relies on that cannot be run from its own
    directory without warnings — and the ownership rule is what makes the central registration
    a convenience rather than a dependency.
    """
    config.addinivalue_line(
        "markers",
        "fixtures: decodes the real reference corpus (slow; needs ffmpeg and the fixture set)",
    )


#: Tags a test into the slow tier.
fixtures_tier = pytest.mark.fixtures

#: Skips when the corpus or ffmpeg is missing, so the suite stays portable.
skip_without_corpus = pytest.mark.skipif(
    not corpus_available,
    reason=f"reference corpus or ffmpeg unavailable (looked in {CORPUS})",
)

#: Both marks, as a list. Passing one `MarkDecorator` to another makes it an *argument* instead
#: of composing them, which silently drops the skip.
CORPUS_MARKS = [fixtures_tier, skip_without_corpus]

#: For fast-tier tests that need a real container but no corpus. NOT the `fixtures` marker:
#: these run in the fast tier on any machine where the bundled binary resolved, which is every
#: machine with the declared dependencies installed.
needs_ffmpeg = pytest.mark.skipif(
    not ffmpeg_available(), reason="no ffmpeg binary could be resolved"
)


def requires_corpus(fn):
    """Decorator form of `CORPUS_MARKS` for individual tests."""
    return fixtures_tier(skip_without_corpus(fn))


# --------------------------------------------------------------------------- builders

#: Luma step between consecutive frames of a counter clip. 6 survives 4:2:0 and H.264 at CRF 18
#: with ~1 unit of noise, so neighbouring frames stay unambiguously distinguishable. Kept small
#: enough that a clip *starting* where another ended still fits under 250 without clipping —
#: a saturated tail would make the last frames indistinguishable, which is exactly the
#: distinction these clips exist to provide.
COUNTER_STEP = 6
COUNTER_BASE = 5


def counter_clip(
    dest: Path,
    n_frames: int = 12,
    *,
    fps: int = 24,
    width: int = 128,
    height: int = 72,
    base: int = COUNTER_BASE,
    audio_hz: int | None = 440,
    audio_volume: float = 0.5,
) -> Path:
    """A clip whose frame N has luma `(N + base) * COUNTER_STEP`.

    Built with the bundled ffmpeg so the fast tier exercises a real container, a real H.264
    encode and a real decode — the three places a frame gets lost — while staying at 128x72 so
    the whole tier stays under a couple of seconds.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    duration = n_frames / fps
    args = [
        "-hide_banner",
        "-y",
        "-f",
        "lavfi",
        "-i",
        (
            f"color=c=gray:s={width}x{height}:r={fps}:d={duration:.6f},"
            f"geq=lum='min(250,(N+{base})*{COUNTER_STEP})':cb=128:cr=128"
        ),
    ]
    if audio_hz is not None:
        args += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={audio_hz}:sample_rate=32000:duration={duration:.6f}",
            "-c:a",
            "aac",
            "-filter:a",
            f"volume={audio_volume}",
        ]
    args += [
        "-c:v",
        "libx264",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-frames:v",
        str(n_frames),
        str(dest),
    ]
    run(args)
    return dest


def shifted_counter_clip(dest: Path, n_frames: int = 12, *, start_frame: int = 11, **kwargs) -> Path:
    """A counter clip that *starts* where another one ended.

    This is the shared-anchor situation in miniature: clip B was generated from clip A's real
    last frame, so B's frame 0 and A's frame N-1 are the same picture. Splicing them untrimmed
    plays that picture twice — the 1-frame stall.
    """
    return counter_clip(dest, n_frames, base=COUNTER_BASE + start_frame, **kwargs)


def frame_means(path: Path, *, width: int = 32, height: int = 18) -> list[float]:
    """Mean luma of every frame of `path`, in order. Used to identify frames by value."""
    from pfs_assembly.measure import decode_grey

    return [float(f.mean()) for f in decode_grey(path, width=width, height=height)]


def still_luma(dest: Path, value: int = 200, *, width: int = 128, height: int = 72) -> Path:
    """A single-frame PNG of uniform luma. Stands in for an end card."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-hide_banner",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x{value:02x}{value:02x}{value:02x}:s={width}x{height}:d=0.04",
            "-frames:v",
            "1",
            str(dest),
        ]
    )
    return dest


def two_clip_timeline(a: Path, b: Path, *, chained: bool, fps: int = 24, frames: int = 12) -> Timeline:
    return plan_timeline(
        [
            ClipInput(source=a, n_frames=frames, chained=False),
            ClipInput(source=b, n_frames=frames, chained=chained),
        ],
        fps=fps,
    )


def synthetic_frames(
    n: int = 40, *, height: int = 18, width: int = 32, seed: int = 5, motion: float = 20.0
) -> np.ndarray:
    """A frame stack with real frame-to-frame change, for the pure measurement tests."""
    rng = np.random.default_rng(seed)
    frames = np.empty((n, height, width), dtype=np.uint8)
    current = rng.uniform(60, 180, size=(height, width))
    for i in range(n):
        current = np.clip(current + rng.normal(0, motion, size=current.shape), 0, 255)
        frames[i] = current.astype(np.uint8)
    return frames


@pytest.fixture
def clip_a(tmp_path: Path) -> Path:
    return counter_clip(tmp_path / "a.mp4")


@pytest.fixture
def clip_b_chained(tmp_path: Path) -> Path:
    return shifted_counter_clip(tmp_path / "b.mp4")
