"""The encode ladder's rung selection (pure) and the delivery artefacts (one small encode)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_assembly.delivery import deliver
from pfs_assembly.encoder import EncodeProfile, FFmpegEncoder
from pfs_assembly.ffmpeg import probe
from pfs_assembly.kdenlive import read_project
from pfs_assembly.ladder import LADDER, encode_ladder, rungs_for
from pfs_assembly.thumbnails import contact_sheet, poster_position_for
from pfs_assembly.timeline import ClipInput, plan_timeline
from pfs_contracts.domain import ClipRole, Rendition

from .conftest import counter_clip, needs_ffmpeg


def test_the_ladder_never_upscales() -> None:
    """A rung above the master's resolution is a bigger file with no extra detail. A 768P
    generation must not be delivered as a fake 1440p."""
    assert [r.label for r in rungs_for(1440)] == ["1440p", "1080p", "720p", "480p"]
    assert [r.label for r in rungs_for(1080)] == ["1080p", "720p", "480p"]
    assert [r.label for r in rungs_for(720)] == ["720p", "480p"]


def test_a_master_smaller_than_every_rung_still_gets_one() -> None:
    """Delivering nothing because the master was small is worse than delivering one honest
    rendition."""
    rungs = rungs_for(240)
    assert len(rungs) == 1
    assert rungs[0].height == 240
    assert rungs[0].label == "240p"


def test_the_rungs_descend_and_their_bitrates_descend_with_them() -> None:
    heights = [r.height for r in LADDER]
    bitrates = [r.bitrate_kbps for r in LADDER]
    assert heights == sorted(heights, reverse=True)
    assert bitrates == sorted(bitrates, reverse=True)


def test_the_poster_comes_from_the_middle_of_the_longest_body_clip() -> None:
    timeline = plan_timeline(
        [
            ClipInput(source=Path("/a.mp4"), n_frames=48, role=ClipRole.OPENER),
            ClipInput(source=Path("/b.mp4"), n_frames=192),
            ClipInput(source=Path("/c.mp4"), n_frames=48, role=ClipRole.END_CARD),
        ]
    )
    # Longest BODY item starts at 48 and runs 192 frames, so its middle is frame 144 = 6.0 s.
    assert poster_position_for(timeline) == pytest.approx(144 / 24)


def test_the_poster_falls_back_when_a_film_has_no_body_clip() -> None:
    timeline = plan_timeline(
        [ClipInput(source=Path("/c.mp4"), n_frames=240, role=ClipRole.END_CARD)]
    )
    assert poster_position_for(timeline) == pytest.approx(10.0 * 0.12)


@needs_ffmpeg
def test_the_ladder_encodes_real_files_with_even_dimensions(tmp_path: Path) -> None:
    """Odd dimensions fail an H.264 4:2:0 encode outright, and a 16:9 downscale produces them
    for half the rungs."""
    master = counter_clip(tmp_path / "master.mp4", 24, width=1280, height=720)
    renditions = encode_ladder(master, dest_dir=tmp_path / "out")
    assert [r.resolution for r in renditions] == ["1280x720", "854x480"]
    for rendition in renditions:
        assert isinstance(rendition, Rendition)
        info = probe(Path(rendition.path))
        assert info.width % 2 == 0 and info.height % 2 == 0
        assert info.has_video


@needs_ffmpeg
def test_delivery_produces_a_master_a_ladder_thumbnails_and_a_project(tmp_path: Path) -> None:
    clip = counter_clip(tmp_path / "a.mp4", 24, width=640, height=360)
    timeline = plan_timeline([ClipInput(source=clip, n_frames=24)])
    delivery = deliver(
        timeline,
        tmp_path / "store",
        render_id="r1",
        encoder=FFmpegEncoder(
            EncodeProfile(width=640, height=360, preset="ultrafast"), normalize_ambience=False
        ),
        profile=EncodeProfile(width=640, height=360, preset="ultrafast"),
    )
    assert delivery.master.exists()
    assert delivery.renditions and Path(delivery.renditions[0].path).exists()
    assert delivery.thumbnails is not None
    assert delivery.thumbnails.poster.exists()
    assert delivery.thumbnails.sheet is not None and delivery.thumbnails.sheet.exists()
    assert len(delivery.thumbnails.sizes) == 3
    assert delivery.project is not None and delivery.project.exists()
    # The exported project is the film's own arithmetic, not an approximation of it.
    assert read_project(delivery.project).timeline.total_frames == timeline.total_frames
    assert "render r1" in delivery.report


@needs_ffmpeg
def test_a_contact_sheet_fills_its_grid(tmp_path: Path) -> None:
    """The modulo form of frame selection silently produces a short sheet when the frame count is
    off by one; a computed output rate always fills it."""
    clip = counter_clip(tmp_path / "a.mp4", 60, width=320, height=180)
    sheet = contact_sheet(clip, tmp_path / "sheet.jpg", columns=3, rows=2, tile_width=64)
    info = probe(sheet)
    assert (info.width, info.height) == (64 * 3, 36 * 2)
