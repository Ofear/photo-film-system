"""`extract_last_frame` — the single highest-value function in this section.

Clip N+1's `first_frame` anchor is clip N's real extracted last frame, and that is what turns a
12-point join into a 2.6-3.7 one (`CLAUDE.md` rule 6). If this returns the wrong frame, every
join in every film silently reverts to the unchained baseline and nothing else in the system
notices — the anchor is a plausible image either way.

So these tests identify the frame by *value*: the counter clip's frame N has luma `(N+5)*6`, so
"which frame came back" is a number, not a judgement.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pfs_assembly.ffmpeg import FFmpegError, count_frames, probe
from pfs_assembly.frames import extract_first_frame, extract_frame_at, extract_last_frame
from pfs_assembly.measure import decode_grey

from .conftest import counter_clip, frame_means, needs_ffmpeg

pytestmark = needs_ffmpeg


def luma_of(image: Path) -> float:
    return float(decode_grey(image, width=32, height=18)[0].mean())


def test_extract_last_frame_returns_the_last_frame_not_the_first(tmp_path: Path) -> None:
    """The failure this catches: a keyframe-accurate seek on a single-keyframe file lands on
    frame 0, so the *first* frame is returned as the last. Silent, and catastrophic."""
    clip = counter_clip(tmp_path / "clip.mp4", 12)
    means = frame_means(clip)
    last = extract_last_frame(clip, tmp_path / "last.png")
    assert luma_of(last) == pytest.approx(means[-1], abs=1.5)
    assert abs(luma_of(last) - means[0]) > 50, "did not return frame 0"


def test_extract_last_frame_is_not_off_by_one(tmp_path: Path) -> None:
    """Frame N-2 instead of N-1 is the other plausible wrong answer: it happens whenever the
    seek target is computed from a duration rounded to milliseconds."""
    clip = counter_clip(tmp_path / "clip.mp4", 12)
    means = frame_means(clip)
    value = luma_of(extract_last_frame(clip, tmp_path / "last.png"))
    assert abs(value - means[-1]) < abs(value - means[-2]), (
        f"closer to the penultimate frame ({means[-2]:.1f}) than the last ({means[-1]:.1f})"
    )


def test_extract_first_frame_returns_frame_zero(tmp_path: Path) -> None:
    clip = counter_clip(tmp_path / "clip.mp4", 12)
    means = frame_means(clip)
    assert luma_of(extract_first_frame(clip, tmp_path / "first.png")) == pytest.approx(
        means[0], abs=1.5
    )


def test_the_two_anchors_are_different_images(tmp_path: Path) -> None:
    """If they were interchangeable, chaining from a clip's END would be indistinguishable from
    chaining from its START, and every join would quietly revert to the 12-point baseline."""
    clip = counter_clip(tmp_path / "clip.mp4", 12)
    first = extract_first_frame(clip, tmp_path / "first.png")
    last = extract_last_frame(clip, tmp_path / "last.png")
    assert first.read_bytes() != last.read_bytes()


def test_a_clip_shorter_than_the_tail_window_still_yields_its_last_frame(tmp_path: Path) -> None:
    """`-sseof -1` on a 3-frame (0.125 s) clip is the case where a tail seek can write nothing.
    The widened retry and the full-decode fallback exist for exactly this."""
    clip = counter_clip(tmp_path / "tiny.mp4", 3)
    means = frame_means(clip)
    assert luma_of(extract_last_frame(clip, tmp_path / "last.png")) == pytest.approx(
        means[-1], abs=1.5
    )


def test_a_single_frame_clip_yields_that_frame(tmp_path: Path) -> None:
    clip = counter_clip(tmp_path / "one.mp4", 1, audio_hz=None)
    last = extract_last_frame(clip, tmp_path / "last.png")
    first = extract_first_frame(clip, tmp_path / "first.png")
    assert luma_of(last) == pytest.approx(luma_of(first), abs=1.0)


def test_a_stale_destination_is_removed_before_the_attempt(tmp_path: Path) -> None:
    """The worst failure mode: every pass writes nothing and the caller gets the *previous*
    clip's anchor, which is a plausible image from the wrong shot. An exception is required."""
    dest = tmp_path / "anchor.png"
    dest.write_bytes(b"previous clip's anchor")
    with pytest.raises((FFmpegError, FileNotFoundError, OSError)):
        extract_last_frame(tmp_path / "does_not_exist.mp4", dest)
    assert not dest.exists() or dest.read_bytes() != b"previous clip's anchor"


def test_extract_frame_at_selects_by_frame_ordinal(tmp_path: Path) -> None:
    clip = counter_clip(tmp_path / "clip.mp4", 12)
    means = frame_means(clip)
    for index in (0, 5, 11):
        path = extract_frame_at(clip, tmp_path / f"f{index}.png", index=index, fps=24)
        assert luma_of(path) == pytest.approx(means[index], abs=1.5), f"frame {index}"
    with pytest.raises(ValueError, match="index must be"):
        extract_frame_at(clip, tmp_path / "neg.png", index=-1, fps=24)


def test_count_frames_is_exact_where_the_header_duration_is_not(tmp_path: Path) -> None:
    """`round(duration * fps)` is right most of the time, which is what makes it dangerous.
    `count_frames` decodes, so it is right always."""
    for n in (1, 3, 12, 37):
        clip = counter_clip(tmp_path / f"c{n}.mp4", n, audio_hz=None)
        assert count_frames(clip) == n


def test_probe_reads_the_shape_and_the_audio_presence(tmp_path: Path) -> None:
    with_audio = counter_clip(tmp_path / "a.mp4", 12)
    silent = counter_clip(tmp_path / "b.mp4", 12, audio_hz=None)
    info = probe(with_audio)
    assert (info.width, info.height, info.fps) == (128, 72, 24.0)
    assert info.has_audio and info.sample_rate > 0
    assert not probe(silent).has_audio


def test_probe_on_a_missing_file_raises_rather_than_returning_zeroes(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        probe(tmp_path / "nope.mp4")


def test_decode_grey_returns_frames_in_order(tmp_path: Path) -> None:
    """The counter clip is monotonic by construction, so a decoder that reorders or drops frames
    shows up as a non-monotonic series."""
    clip = counter_clip(tmp_path / "clip.mp4", 12)
    frames = decode_grey(clip, width=32, height=18)
    means = np.array([f.mean() for f in frames])
    assert frames.shape == (12, 18, 32)
    assert np.all(np.diff(means) > 3.0), f"not monotonic: {means.round(1)}"
