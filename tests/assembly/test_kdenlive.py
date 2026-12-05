"""Editor-project export and the MLT reader that reads the hand assembly.

The reader is not a convenience: it is how this section's cut points get compared with a human's.
So it is tested on the two things that make the reference project non-trivial — inclusive `out`
timecodes, and two overlapping video tracks where the upper one wins.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_assembly.kdenlive import read_project, write_project
from pfs_assembly.timeline import ClipInput, MusicBed, TimelineError, plan_timeline

TWO_TRACK_PROJECT = """<?xml version="1.0"?>
<mlt LC_NUMERIC="C" version="7.38.0" root="/media">
 <profile frame_rate_num="24" frame_rate_den="1" width="2560" height="1440"/>
 <producer id="black"><property name="resource">black</property><property name="mlt_service">color</property></producer>
 <chain id="c1"><property name="resource">/media/one.mp4</property></chain>
 <chain id="c2"><property name="resource">/media/two.mp4</property></chain>
 <chain id="c3"><property name="resource">song.mp3</property></chain>
 <playlist id="pl_music">
  <blank length="00:00:01.000"/>
  <entry producer="c3" in="00:00:00.000" out="00:00:03.958"/>
 </playlist>
 <playlist id="pl_empty_a"/>
 <playlist id="pl_lower">
  <entry producer="c1" in="00:00:00.000" out="00:00:01.958"/>
 </playlist>
 <playlist id="pl_empty_v"/>
 <playlist id="pl_upper">
  <blank length="00:00:01.500"/>
  <entry producer="c2" in="00:00:00.000" out="00:00:01.458"/>
 </playlist>
 <playlist id="pl_empty_v2"/>
 <tractor id="tr_audio">
  <property name="kdenlive:audio_track">1</property>
  <track hide="video" producer="pl_music"/>
  <track hide="video" producer="pl_empty_a"/>
 </tractor>
 <tractor id="tr_lower">
  <track hide="audio" producer="pl_lower"/>
  <track hide="audio" producer="pl_empty_v"/>
 </tractor>
 <tractor id="tr_upper">
  <track hide="audio" producer="pl_upper"/>
  <track hide="audio" producer="pl_empty_v2"/>
 </tractor>
 <tractor id="tr_main">
  <track producer="black"/>
  <track producer="tr_audio" hide="video"/>
  <track producer="tr_lower"/>
  <track producer="tr_upper"/>
 </tractor>
 <tractor id="tr_project"><property name="kdenlive:projectTractor">1</property><track producer="tr_main"/></tractor>
</mlt>
"""


def test_the_upper_track_cuts_the_lower_one_short(tmp_path: Path) -> None:
    """The reference project's clips overlap by 6-17 frames with no transition of any kind, so
    the upper track covering the lower one *is* an early cut. Reading it any other way invents a
    dissolve the project does not contain.

    Lower track: one.mp4 for 48 frames (out=1.958s is inclusive). Upper: two.mp4 from frame 36
    for 36 frames. So the film is one.mp4 0-35, then two.mp4 0-35: a cut at 36, total 72.
    """
    project = tmp_path / "p.kdenlive"
    project.write_text(TWO_TRACK_PROJECT)
    read = read_project(project)
    assert read.fps == 24
    assert (read.width, read.height) == (2560, 1440)
    assert [i.source.name for i in read.timeline.items] == ["one.mp4", "two.mp4"]
    assert [(i.src_in, i.length) for i in read.timeline.items] == [(0, 36), (0, 36)]
    assert read.timeline.cut_frames == (36,)
    assert read.timeline.total_frames == 72
    assert read.gaps == ()


def test_the_music_track_is_found_with_its_start_frame(tmp_path: Path) -> None:
    """The reference project flags `kdenlive:audio_track` on the *tractor*, not the playlist, so a
    reader that filters playlists by that property finds no music at all."""
    project = tmp_path / "p.kdenlive"
    project.write_text(TWO_TRACK_PROJECT)
    read = read_project(project)
    assert read.music is not None
    assert read.music.source.name == "song.mp3"
    assert read.music.start_frame == 24, "one second in, at 24 fps"
    assert read.music.source.is_absolute(), "a relative resource is resolved against mlt @root"


def test_a_gap_between_clips_is_reported_rather_than_filled(tmp_path: Path) -> None:
    """A hole means the finished film had black frames there. A `Timeline` is gapless by
    construction, so filling it silently would be inventing content."""
    project = tmp_path / "gap.kdenlive"
    project.write_text(
        TWO_TRACK_PROJECT.replace(
            '<blank length="00:00:01.500"/>', '<blank length="00:00:03.000"/>'
        )
    )
    read = read_project(project)
    assert read.gaps == ((48, 72),)


def test_a_file_without_a_profile_is_not_a_project(tmp_path: Path) -> None:
    bad = tmp_path / "bad.kdenlive"
    bad.write_text('<?xml version="1.0"?><mlt><playlist id="p"/></mlt>')
    with pytest.raises(TimelineError, match="no <profile>"):
        read_project(bad)


def roundtrip(tmp_path: Path, timeline):
    project = write_project(timeline, tmp_path / "out.kdenlive")
    return read_project(project)


def test_an_exported_project_reads_back_with_the_same_cuts(tmp_path: Path) -> None:
    """The export is only worth shipping if it *is* the film. Frame counts and cut points must
    survive the timecode round trip, which is where MLT's inclusive `out` bites."""
    timeline = plan_timeline(
        [
            ClipInput(source=tmp_path / "a.mp4", n_frames=158),
            ClipInput(source=tmp_path / "b.mp4", n_frames=192, chained=True),
            ClipInput(source=tmp_path / "c.mp4", n_frames=124, chained=True),
        ]
    )
    read = roundtrip(tmp_path, timeline)
    assert read.timeline.total_frames == timeline.total_frames
    assert read.timeline.cut_frames == timeline.cut_frames
    assert [i.src_in for i in read.timeline.items] == [0, 1, 1]


def test_an_exported_still_keeps_its_length(tmp_path: Path) -> None:
    """A `qimage` producer without an explicit length lasts one frame, so an end card exported
    that way disappears."""
    timeline = plan_timeline(
        [
            ClipInput(source=tmp_path / "a.mp4", n_frames=48),
            ClipInput(source=tmp_path / "card.png", n_frames=335, is_still=True),
        ]
    )
    read = roundtrip(tmp_path, timeline)
    assert read.timeline.items[1].length == 335
    assert read.timeline.items[1].is_still
    assert read.timeline.total_frames == 383


def test_an_exported_music_bed_keeps_its_offset(tmp_path: Path) -> None:
    timeline = plan_timeline(
        [ClipInput(source=tmp_path / "a.mp4", n_frames=4215)],
        music=MusicBed(source=tmp_path / "song.mp3", start_frame=730),
    )
    read = roundtrip(tmp_path, timeline)
    assert read.music is not None
    assert read.music.start_frame == 730


def test_the_export_contains_no_transition_between_clips(tmp_path: Path) -> None:
    """`CLAUDE.md` rule 4. A generated project that opens with dissolves between every clip would
    hand the user the exact artefact the whole system exists to avoid."""
    timeline = plan_timeline(
        [ClipInput(source=tmp_path / f"{n}.mp4", n_frames=48, chained=n > 0) for n in range(3)]
    )
    text = write_project(timeline, tmp_path / "out.kdenlive").read_text()
    for banned in ("luma", "dissolve", "mix", "qtblend", "wipe"):
        assert banned not in text.lower(), banned
