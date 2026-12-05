"""The filtergraph as a string. Pure — no encode, so filter *order* is testable directly.

Order is where the frame-accuracy lives, and it is invisible in the output of a passing encode:
a graph that trims before converting the frame rate produces a film of the right length from
24 fps sources and the wrong length from anything else.
"""

from __future__ import annotations

from pathlib import Path

from pfs_assembly.encoder import EncodeProfile, _item_video_chain
from pfs_assembly.repair import JoinRepair
from pfs_assembly.timeline import Item

PROFILE = EncodeProfile(width=2560, height=1440, fps=24)


def item(**kwargs) -> Item:
    base = {"source": Path("/gen/clip.mp4"), "src_in": 70, "length": 109}
    return Item(**{**base, **kwargs})


def test_the_frame_rate_conversion_comes_before_the_trim() -> None:
    """`trim`'s `start_frame` counts the frames reaching it. Converting first means those are
    timeline frames; converting after would change an item's length whenever a source's rate
    differed from the film's."""
    chain = _item_video_chain(item(), 24, PROFILE, 0, "v0")
    assert chain.index("fps=24") < chain.index("trim="), chain


def test_the_trim_is_expressed_in_frames_never_in_seconds() -> None:
    chain = _item_video_chain(item(src_in=70, length=109), 24, PROFILE, 0, "v0")
    assert "trim=start_frame=70:end_frame=179" in chain
    assert "trim=start=" not in chain, "a seconds-based trim is a rounding argument"


def test_the_film_never_contains_a_dissolve_a_fade_or_a_blend() -> None:
    """`CLAUDE.md` rule 4: light, colour and atmosphere read as blending and produce the
    PowerPoint dissolve the user rejects. The assembly must not reintroduce it to hide a splice —
    the fix for a duplicated frame is a trim, not a crossfade (`docs/01 §8`)."""
    chain = _item_video_chain(item(), 24, PROFILE, 3, "v3")
    for banned in ("xfade", "blend", "fade=", "dissolve", "luma", "mix"):
        assert banned not in chain, f"{banned!r} in {chain!r}"


def test_a_smaller_source_is_pillarboxed_rather_than_stretched() -> None:
    """The reference film's bumper is 1280x720 inside a 2560x1440 project."""
    chain = _item_video_chain(item(), 24, PROFILE, 0, "v0")
    assert "force_original_aspect_ratio=decrease" in chain
    assert "pad=2560:1440" in chain
    assert "setsar=1" in chain, "a mismatched SAR makes concat fail on one unlucky input"


def test_a_still_is_trimmed_from_zero_because_its_input_is_generated():
    """A looped image input starts at frame 0 by construction, so applying the item's `src_in`
    to it would drop the beginning of an end card."""
    chain = _item_video_chain(item(is_still=True, src_in=70, length=24), 24, PROFILE, 0, "v0")
    assert "trim=start_frame=0:end_frame=24" in chain


def test_the_repair_ramp_is_absent_unless_a_repair_is_attached() -> None:
    """Auto-repair is gated (AC-M1-03b), so the default graph must not contain it."""
    assert "crop=" not in _item_video_chain(item(), 24, PROFILE, 0, "v0")
    repaired = _item_video_chain(
        item(repair=JoinRepair(scale_x=1.02, shift_x=-0.008, brightness_delta=3.0)),
        24,
        PROFILE,
        0,
        "v0",
    )
    assert "crop=" in repaired and "eval=frame" in repaired
    assert "eq=brightness=" in repaired
    # After `setpts` the item's own `t` starts at 0, which is what the decay is written against.
    assert repaired.index("setpts=PTS-STARTPTS") < repaired.index("crop=")


def test_an_identity_repair_adds_no_filters_at_all() -> None:
    """A repair that corrects nothing must not cost a crop-and-rescale round trip, which would
    resample every pixel of a film for no reason."""
    chain = _item_video_chain(item(repair=JoinRepair()), 24, PROFILE, 0, "v0")
    assert "crop=" not in chain
