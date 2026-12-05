"""Decoding, the derived series, and contact sheets."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pfs_qc.contact_sheet import SHEET_FRAMES, render_contact_sheet, render_contact_sheet_ffmpeg
from pfs_qc.decode import (
    DecodedClip,
    DecodeError,
    decode,
    decode_image,
    extract_last_frame,
    ffmpeg_available,
    probe,
)
from pfs_qc.thresholds import ANALYSIS_FPS, ANALYSIS_HEIGHT, ANALYSIS_WIDTH

from .conftest import requires_corpus, synthetic_clip

CORPUS_CLIP = None


def test_the_analysis_basis_is_the_documented_one():
    """Changing any of these invalidates every motion threshold.

    This basis reproduces the recorded mean motion of the 41%-frozen clip to 13.19 against a
    documented 13.20; at full resolution the same clip measures 14.15.
    """
    assert (ANALYSIS_FPS, ANALYSIS_WIDTH, ANALYSIS_HEIGHT) == (6, 320, 180)


def test_decoded_clip_rejects_a_non_frame_array():
    with pytest.raises(DecodeError, match="expected"):
        DecodedClip(frames=np.zeros((10, 10)))


def test_decoded_clip_rejects_an_empty_array():
    with pytest.raises(DecodeError):
        DecodedClip(frames=np.zeros((0, 10, 10)))


def test_luma_and_spatial_std_are_per_frame():
    frames = np.stack([np.full((4, 4), 10.0), np.full((4, 4), 200.0)])
    clip = DecodedClip(frames=frames)
    assert clip.luma.tolist() == [10.0, 200.0]
    assert clip.spatial_std.tolist() == [0.0, 0.0]


def test_diffs_has_one_fewer_entry_than_frames():
    clip = synthetic_clip(10)
    assert clip.diffs.shape == (9,)


def test_diffs_of_a_single_frame_clip_is_empty():
    clip = DecodedClip(frames=np.zeros((1, 4, 4)))
    assert clip.diffs.size == 0


def test_diffs_are_zero_for_a_held_frame():
    frames = np.repeat(np.full((1, 4, 4), 77.0), 5, axis=0)
    assert DecodedClip(frames=frames).diffs.tolist() == [0.0, 0.0, 0.0, 0.0]


def test_first_and_last_frame():
    frames = np.stack([np.full((4, 4), float(i)) for i in range(5)])
    clip = DecodedClip(frames=frames)
    assert clip.first_frame.mean() == 0.0
    assert clip.last_frame.mean() == 4.0


def test_still_indices_span_the_whole_clip():
    clip = synthetic_clip(40)
    indices = clip.still_indices(SHEET_FRAMES)
    assert len(indices) == SHEET_FRAMES
    assert indices[0] == 0
    assert indices[-1] == 39


def test_still_indices_on_a_short_clip_returns_what_exists():
    assert synthetic_clip(3).still_indices(8) == [0, 1, 2]


def test_still_indices_rejects_a_zero_count():
    with pytest.raises(ValueError, match="count must be"):
        synthetic_clip(5).still_indices(0)


def test_seconds_for_samples_uses_the_analysis_fps():
    assert synthetic_clip(10).seconds_for_samples(11) == pytest.approx(11 / 6)


def test_derived_series_are_cached():
    clip = synthetic_clip(8)
    assert clip.diffs is clip.diffs  # decode once, measure many times


def test_decode_rejects_a_missing_file():
    with pytest.raises(DecodeError, match="no such file"):
        decode(Path("/nonexistent/clip.mp4"))


def test_decode_image_rejects_a_missing_file():
    with pytest.raises(DecodeError, match="no such file"):
        decode_image(Path("/nonexistent/anchor.png"))


def test_extract_last_frame_rejects_a_missing_file():
    with pytest.raises(DecodeError, match="no such file"):
        extract_last_frame(Path("/nonexistent/clip.mp4"))


def test_render_contact_sheet_writes_a_montage(tmp_path: Path):
    clip = synthetic_clip(30)
    dest = render_contact_sheet(clip, tmp_path / "sheets" / "sheet.png")
    assert dest.exists()
    from PIL import Image

    with Image.open(dest) as img:
        assert img.size == (320 * SHEET_FRAMES, 180)


def test_render_contact_sheet_handles_a_clip_shorter_than_the_sheet(tmp_path: Path):
    dest = render_contact_sheet(synthetic_clip(3), tmp_path / "s.png")
    from PIL import Image

    with Image.open(dest) as img:
        assert img.size == (320 * 3, 180)


@requires_corpus
def test_ffmpeg_is_available_when_the_corpus_is():
    assert ffmpeg_available()


@requires_corpus
def test_probe_reads_real_dimensions():
    from .conftest import CORPUS

    clip = next(CORPUS.glob("clip_17_*.mp4"))
    meta = probe(clip)
    assert (meta["width"], meta["height"]) == (2560.0, 1440.0)
    assert meta["duration"] > 0.0


@requires_corpus
def test_decode_produces_the_analysis_basis():
    from .conftest import CORPUS

    clip = decode(next(CORPUS.glob("clip_17_*.mp4")))
    assert clip.frames.shape[1:] == (ANALYSIS_HEIGHT, ANALYSIS_WIDTH)
    assert clip.fps == float(ANALYSIS_FPS)
    assert clip.source_width == 2560
    assert clip.n_frames > 10


@requires_corpus
def test_decode_image_reads_an_anchor():
    from .conftest import ANCHORS

    frame = decode_image(ANCHORS / "endcard_16x9.png")
    assert frame.shape == (ANALYSIS_HEIGHT, ANALYSIS_WIDTH)
    assert frame.mean() > 200.0  # the end card is a bright card


@requires_corpus
def test_extract_last_frame_differs_from_the_first():
    from .conftest import CORPUS

    clip_path = next(CORPUS.glob("clip_17_*.mp4"))
    last = extract_last_frame(clip_path)
    first = decode(clip_path).first_frame
    assert np.abs(last - first).mean() > 5.0


@requires_corpus
def test_render_contact_sheet_ffmpeg_writes_a_colour_sheet(tmp_path: Path):
    from .conftest import CORPUS

    dest = render_contact_sheet_ffmpeg(next(CORPUS.glob("clip_17_*.mp4")), tmp_path / "c.png")
    assert dest.exists() and dest.stat().st_size > 1000


def test_render_contact_sheet_ffmpeg_raises_on_a_missing_file(tmp_path: Path):
    with pytest.raises(DecodeError, match="contact sheet failed"):
        render_contact_sheet_ffmpeg(Path("/nonexistent/x.mp4"), tmp_path / "c.png")
