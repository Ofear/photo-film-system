"""The splice itself: does the assembled film have a 1-frame stall at the join?

AC-M1-08 is *"the criterion that matters most"* and it is the user's own complaint: *"those tiny
things make the work longer and not just put one after another and play."* This module proves the
trim works on a real encode, at 128x72 so it costs a second.

The pair of tests is deliberate. The one asserting the stall is *absent* after trimming is
worthless on its own — a metric that never fires proves nothing — so its sibling asserts the same
measurement *finds* the stall when the trim is switched off. Together they show the trim is what
removes it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from pfs_assembly.encoder import EncodeProfile, FFmpegEncoder
from pfs_assembly.ffmpeg import count_frames
from pfs_assembly.measure import (
    decode_grey,
    detect_cuts,
    frame_diffs,
    stalls_at,
    verify_placement,
)
from pfs_assembly.timeline import (
    ClipInput,
    MusicBed,
    Timeline,
    TimelineError,
    plan_timeline,
)

from .conftest import (
    counter_clip,
    needs_ffmpeg,
    shifted_counter_clip,
    still_luma,
    two_clip_timeline,
)

pytestmark = needs_ffmpeg

#: Small enough to encode in about a second, large enough that H.264 is doing real work.
PROFILE = EncodeProfile(width=128, height=72, fps=24, preset="ultrafast", crf=20)


def encoder() -> FFmpegEncoder:
    # Ambience normalization is measured separately; leaving it on here would add 25 ebur128
    # passes to a test about pictures.
    return FFmpegEncoder(PROFILE, normalize_ambience=False)


def test_the_shared_anchor_frame_is_a_stall_when_it_is_not_trimmed(tmp_path: Path) -> None:
    a = counter_clip(tmp_path / "a.mp4", 12)
    b = shifted_counter_clip(tmp_path / "b.mp4", 12)  # b's frame 0 == a's frame 11
    timeline = two_clip_timeline(a, b, chained=False)  # no trim
    result = encoder().assemble(timeline, tmp_path / "untrimmed.mp4")
    frames = decode_grey(result.master, width=32, height=18)
    stalls = stalls_at(frames, timeline.cut_frames, window=2)
    assert stalls, (
        "the duplicated anchor frame should read as a stall when untrimmed; "
        f"diffs at the join: {frame_diffs(frames)[10:14].round(3)}"
    )
    assert any(s.frame == timeline.cut_frames[0] - 1 for s in stalls)


def test_the_trim_removes_it(tmp_path: Path) -> None:
    a = counter_clip(tmp_path / "a.mp4", 12)
    b = shifted_counter_clip(tmp_path / "b.mp4", 12)
    timeline = two_clip_timeline(a, b, chained=True)
    result = encoder().assemble(timeline, tmp_path / "trimmed.mp4")
    frames = decode_grey(result.master, width=32, height=18)
    assert stalls_at(frames, timeline.cut_frames, window=2) == ()
    assert result.frames_written == timeline.total_frames == 23


def test_the_rendered_film_has_exactly_the_frames_the_timeline_planned(tmp_path: Path) -> None:
    """`assemble` refuses to return a result whose frame count disagrees with the plan, because a
    cut point that is one frame off is not a cut point that matches."""
    a = counter_clip(tmp_path / "a.mp4", 12)
    b = counter_clip(tmp_path / "b.mp4", 7)
    timeline = plan_timeline(
        [ClipInput(source=a, n_frames=12), ClipInput(source=b, n_frames=7, chained=True)]
    )
    result = encoder().assemble(timeline, tmp_path / "film.mp4")
    assert timeline.total_frames == 18
    assert count_frames(result.master) == 18
    assert result.frame_delta == 0


def test_cut_points_land_where_the_timeline_says(tmp_path: Path) -> None:
    """Three clips at distinct luma ranges, so each cut is a real discontinuity the detector can
    find independently of the plan it is being compared to."""
    a = counter_clip(tmp_path / "a.mp4", 12, base=2)
    b = counter_clip(tmp_path / "b.mp4", 12, base=20)
    c = counter_clip(tmp_path / "c.mp4", 12, base=38)
    timeline = plan_timeline([ClipInput(source=p, n_frames=12) for p in (a, b, c)])
    result = encoder().assemble(timeline, tmp_path / "film.mp4")
    frames = decode_grey(result.master, width=32, height=18)
    detected = detect_cuts(frames)
    assert timeline.cut_frames == (12, 24)
    for want in timeline.cut_frames:
        assert any(abs(d - want) <= 1 for d in detected), f"no cut near {want} in {detected}"


def test_a_still_is_held_for_its_planned_length_and_carries_silence(tmp_path: Path) -> None:
    """The end card. A still needs an explicit length or it lasts one frame, and it needs
    synthesized silence or `concat` produces a film whose audio is shorter than its picture."""
    clip = counter_clip(tmp_path / "a.mp4", 12)
    card = still_luma(tmp_path / "card.png", 200)
    timeline = plan_timeline(
        [
            ClipInput(source=clip, n_frames=12),
            ClipInput(source=card, n_frames=24, is_still=True),
        ]
    )
    result = encoder().assemble(timeline, tmp_path / "film.mp4")
    assert result.frames_written == 36
    frames = decode_grey(result.master, width=32, height=18)
    tail = np.array([f.mean() for f in frames[12:]])
    assert tail.std() < 1.0, f"the still should not vary: {tail.round(2)}"


def test_a_source_at_the_wrong_frame_rate_is_refused_before_the_encode(tmp_path: Path) -> None:
    """A frame-indexed trim on a 30 fps source would remove a different frame than the one that
    was counted, so the shared-anchor trim would silently miss."""
    odd = counter_clip(tmp_path / "odd.mp4", 12, fps=30)
    timeline = plan_timeline([ClipInput(source=odd, n_frames=12)], fps=24)
    with pytest.raises(TimelineError, match="fps"):
        encoder().assemble(timeline, tmp_path / "film.mp4")


def test_music_is_mixed_under_the_film_and_does_not_change_its_length(tmp_path: Path) -> None:
    clip = counter_clip(tmp_path / "a.mp4", 24)
    song = counter_clip(tmp_path / "song.mp4", 96, audio_hz=220)
    timeline = plan_timeline(
        [ClipInput(source=clip, n_frames=24)],
        music=MusicBed(source=song, start_frame=6, gain_db=-10.0, duck_db=-6.0, fade_out_frames=6),
    )
    result = encoder().assemble(timeline, tmp_path / "film.mp4")
    assert result.frames_written == 24
    assert "sidechaincompress" in result.filtergraph


def test_concat_is_literal_and_does_not_secretly_trim(tmp_path: Path) -> None:
    """The protocol's `concat` cannot express a trim, so it must not perform one. A protocol
    method that quietly edits its input is worse than a limited one."""
    a = counter_clip(tmp_path / "a.mp4", 12)
    b = shifted_counter_clip(tmp_path / "b.mp4", 12)
    out = encoder().concat([a, b], None, tmp_path / "plain.mp4")
    assert count_frames(out) == 24
    frames = decode_grey(out, width=32, height=18)
    assert stalls_at(frames, (12,), window=2), "the duplicated frame is still there, as promised"


def test_every_cut_shows_the_planned_source_frame(tmp_path: Path) -> None:
    """The cut-point claim, verified by frame identity rather than by a scene-change detector.

    A chained join is deliberately quieter than the motion inside the shots, so "a discontinuity
    was detected near the right timestamp" is not available as evidence on well-made material
    (measured on the reference film: 2 of its 24 cuts are visible to a diff-peak detector). Asking
    *which source frame is at this timeline frame* works regardless.
    """
    a = counter_clip(tmp_path / "a.mp4", 12, base=2)
    b = counter_clip(tmp_path / "b.mp4", 12, base=20)
    c = counter_clip(tmp_path / "c.mp4", 12, base=38)
    timeline = plan_timeline(
        [
            ClipInput(source=a, n_frames=12),
            ClipInput(source=b, n_frames=12, chained=True),
            ClipInput(source=c, n_frames=12, chained=True),
        ]
    )
    result = encoder().assemble(timeline, tmp_path / "film.mp4")
    check = verify_placement(result.master, timeline, width=32, height=18)
    assert check.ok, check.summary
    assert check.exact == 3, check.summary
    # The trimmed clips start at source frame 1, and that is what the film shows.
    assert [c.planned_src_frame for c in check.cuts] == [0, 1, 1]


def test_placement_verification_catches_a_film_built_from_the_wrong_frames(tmp_path: Path) -> None:
    """A verifier that cannot fail is decoration. Rendering an off-by-one timeline and checking it
    against the intended one must report the misplacement."""
    a = counter_clip(tmp_path / "a.mp4", 12, base=2)
    b = counter_clip(tmp_path / "b.mp4", 12, base=20)
    intended = plan_timeline(
        [ClipInput(source=a, n_frames=12), ClipInput(source=b, n_frames=12, chained=True)]
    )
    wrong = Timeline(
        items=(
            intended.items[0],
            replace(intended.items[1], src_in=6, length=6),
        ),
        fps=24,
    )
    rendered = encoder().assemble(wrong, tmp_path / "wrong.mp4")
    check = verify_placement(rendered.master, intended, width=32, height=18)
    assert not check.ok
    assert check.misplaced[0].source == "b.mp4"
