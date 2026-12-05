"""Both encoders pass the same conformance suite — the fake and the real one, unchanged.

*"A fake that's easier than reality is a lie nine sections inherit"* (`CLAUDE.md`). The only thing
the two runs differ in is how a test clip is made: real container versus bytes. Everything
asserted is identical.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pfs_assembly.conformance import REQUIRED_METHODS, check_behaviour, check_protocol, run_all
from pfs_assembly.encoder import EncodeProfile, FFmpegEncoder
from pfs_assembly.fake import FakeEncoder
from pfs_assembly.ffmpeg import count_frames
from pfs_assembly.measure import verify_placement
from pfs_assembly.timeline import ClipInput, plan_timeline, timeline_from_cuts
from pfs_contracts.domain.values import ClipCut
from pfs_contracts.protocols import Encoder, FilmAssembler

from .conftest import counter_clip, needs_ffmpeg


def fake_clip(dest: Path, frames: int) -> Path:
    dest.write_bytes(b"fake clip " + str(frames).encode())
    return dest


def test_the_fake_passes_the_whole_suite(tmp_path: Path) -> None:
    assert run_all(FakeEncoder(), tmp_path, fake_clip) == []


@needs_ffmpeg
def test_the_real_encoder_passes_the_same_suite(tmp_path: Path) -> None:
    encoder = FFmpegEncoder(
        EncodeProfile(width=128, height=72, preset="ultrafast"), normalize_ambience=False
    )
    assert run_all(encoder, tmp_path, counter_clip) == []


@pytest.mark.parametrize("encoder", [FakeEncoder(), FFmpegEncoder()])
def test_both_satisfy_the_runtime_checkable_protocol(encoder: object) -> None:
    """`isinstance` is the one cheap place a missing protocol method stops being silent. Without
    it, an `Encoder` lacking `extract_last_frame` type-checks, annotates and imports fine, and
    fails at the moment a film is being assembled."""
    assert isinstance(encoder, Encoder)
    assert check_protocol(encoder) == []


def test_the_suite_actually_fails_an_incomplete_encoder() -> None:
    """A conformance suite that cannot fail is decoration. This is the failure it exists for:
    `extract_last_frame` missing, which is the load-bearing method."""

    class Incomplete:
        def concat(self, clips, audio, dest):
            return dest

        def ladder(self, master):
            return []

        def extract_first_frame(self, video, dest):
            return dest

    failures = check_protocol(Incomplete())
    assert any("extract_last_frame" in f for f in failures)
    assert any("isinstance" in f for f in failures)
    assert not isinstance(Incomplete(), Encoder)


def test_the_suite_fails_an_encoder_whose_two_anchors_are_the_same_image(tmp_path: Path) -> None:
    """The bug this catches is the system's worst: if a clip's first and last frames are
    interchangeable, chaining is a no-op and every join reverts to the 12-point baseline."""

    class Confused(FakeEncoder):
        def extract_last_frame(self, video: Path, dest: Path) -> Path:
            return self.extract_first_frame(video, dest)

    failures = check_behaviour(Confused(), tmp_path, fake_clip)
    assert any("identical content" in f for f in failures)


def test_required_methods_are_the_protocols_own(tmp_path: Path) -> None:
    assert set(REQUIRED_METHODS) == {
        "concat",
        "ladder",
        "extract_last_frame",
        "extract_first_frame",
    }


def test_the_fake_records_its_calls_in_order(tmp_path: Path) -> None:
    """What lets the orchestrator assert "exactly one concat, after every segment was released"
    with no video file in existence."""
    encoder = FakeEncoder()
    a = fake_clip(tmp_path / "a.mp4", 12)
    encoder.extract_last_frame(a, tmp_path / "last.png")
    encoder.concat([a], None, tmp_path / "film.mp4")
    encoder.ladder(tmp_path / "film.mp4")
    assert [name for name, _ in encoder.calls] == ["extract_last_frame", "concat", "ladder"]


def test_the_fake_writes_the_timelines_arithmetic_so_cuts_are_assertable_offline(
    tmp_path: Path,
) -> None:
    encoder = FakeEncoder()
    timeline = plan_timeline(
        [
            ClipInput(source=fake_clip(tmp_path / "a.mp4", 158), n_frames=158),
            ClipInput(source=fake_clip(tmp_path / "b.mp4", 192), n_frames=192, chained=True),
        ]
    )
    written = json.loads(encoder.assemble(timeline, tmp_path / "film.json").read_text())
    assert written["total_frames"] == 349
    assert written["cut_frames"] == [158]


def test_the_fake_refuses_a_missing_input(tmp_path: Path) -> None:
    """"The file wasn't there" is the most common real failure; a fake that shrugs at it teaches
    callers not to handle it."""
    with pytest.raises(FileNotFoundError):
        FakeEncoder().concat([tmp_path / "nope.mp4"], None, tmp_path / "film.mp4")


# --------------------------------------------------------------------------- FilmAssembler


@pytest.mark.parametrize("encoder", [FakeEncoder(), FFmpegEncoder()])
def test_both_satisfy_film_assembler(encoder: object) -> None:
    """S1's ruling on `docs/ccr/assembly-encoder-cannot-express-a-trim.md`: a separate
    `runtime_checkable` protocol, because adding a member to `Encoder` breaks `isinstance` for
    every existing implementation even with a body (AC-C-08)."""
    assert isinstance(encoder, FilmAssembler)
    assert isinstance(encoder, Encoder), "the two protocols are independent, not exclusive"


def test_the_protocols_method_name_is_not_assemble() -> None:
    """The name is load-bearing and the reason is worth pinning.

    `FilmAssembler` is structural. Had its method been called `assemble`, this class's native
    `assemble(timeline, dest)` — a completely different signature — would have satisfied
    `isinstance` while being incompatible: a silent false positive at exactly the Wave 3 swap the
    protocol exists to protect. Renaming `assemble_cuts` back to `assemble` must fail here.
    """
    assert "assemble_cuts" in FilmAssembler.__protocol_attrs__
    assert "assemble" not in FilmAssembler.__protocol_attrs__


def test_an_encoder_with_only_the_native_entry_point_is_not_a_film_assembler() -> None:
    """The false positive the naming avoids, demonstrated: a class with a rich `assemble` and no
    `assemble_cuts` must not pass."""

    class NativeOnly(FakeEncoder):
        assemble_cuts = None  # type: ignore[assignment]

    assert not isinstance(NativeOnly(), FilmAssembler)
    assert any("assemble_cuts" in f for f in check_protocol(NativeOnly()))


@needs_ffmpeg
def test_the_adapter_renders_exactly_the_frames_the_cut_list_asked_for(tmp_path: Path) -> None:
    """The failure a thin adapter actually has: dropping `src_in` or `length` on the way through.
    Invisible unless the rendered frames are counted and identified."""
    a = counter_clip(tmp_path / "a.mp4", 12, base=2)
    b = counter_clip(tmp_path / "b.mp4", 12, base=20)
    encoder = FFmpegEncoder(
        EncodeProfile(width=128, height=72, preset="ultrafast"), normalize_ambience=False
    )
    cuts = [
        ClipCut(source=a, src_in=0, length=12),
        ClipCut(source=b, src_in=1, length=11),
    ]
    film = encoder.assemble_cuts(cuts, None, tmp_path / "film.mp4", fps=24)
    assert count_frames(film) == 23, "12 + 11, i.e. the trim reached the encoder"

    equivalent = timeline_from_cuts(cuts, fps=24)
    check = verify_placement(film, equivalent, width=32, height=18)
    assert check.ok and check.exact == 2, check.summary
    assert [c.planned_src_frame for c in check.cuts] == [0, 1]


@needs_ffmpeg
def test_the_adapter_and_the_native_path_produce_the_same_film(tmp_path: Path) -> None:
    """One implementation of the cut arithmetic, not two that can drift."""
    a = counter_clip(tmp_path / "a.mp4", 12, base=2)
    encoder = FFmpegEncoder(
        EncodeProfile(width=128, height=72, preset="ultrafast"), normalize_ambience=False
    )
    cuts = [ClipCut(source=a, src_in=1, length=11)]
    through_protocol = encoder.assemble_cuts(cuts, None, tmp_path / "protocol.mp4", fps=24)
    native = encoder.assemble(timeline_from_cuts(cuts, fps=24), tmp_path / "native.mp4")
    assert count_frames(through_protocol) == count_frames(native.master) == 11


def test_the_fake_records_the_cut_list_so_trims_are_assertable_offline(tmp_path: Path) -> None:
    encoder = FakeEncoder(frames_per_clip=158)
    a = fake_clip(tmp_path / "a.mp4", 158)
    b = fake_clip(tmp_path / "b.mp4", 158)
    written = encoder.assemble_cuts(
        [ClipCut(source=a), ClipCut(source=b, src_in=1)],
        None,
        tmp_path / "film.json",
        fps=24,
    )
    assert encoder.cut_lists == [(ClipCut(source=a), ClipCut(source=b, src_in=1))]
    film = json.loads(Path(written).read_text())
    assert film["total_frames"] == 315, "158 + 157: the second clip's head trim is honoured"
    assert film["cut_frames"] == [158]


def test_the_fake_refuses_an_empty_cut_list_and_a_missing_source(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one cut"):
        FakeEncoder().assemble_cuts([], None, tmp_path / "film.json", fps=24)
    with pytest.raises(FileNotFoundError):
        FakeEncoder().assemble_cuts(
            [ClipCut(source=tmp_path / "nope.mp4")], None, tmp_path / "film.json", fps=24
        )
