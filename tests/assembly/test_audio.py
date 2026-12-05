"""Ambience gains and the audio filtergraph. Pure — the arithmetic and the strings, no ffmpeg.

The claim under test is "no audible ambience jumps", and the measurable form of it is *the
maximum level step between neighbouring items goes below the audible threshold*. That is
arithmetic over measurements, so it is checked here rather than only against the corpus.
"""

from __future__ import annotations

import pytest

from pfs_assembly.audio import (
    AUDIBLE_STEP_LU,
    MAX_GAIN_DB,
    item_audio_chain,
    mix_chain,
    music_chain,
    plan_ambience,
)
from pfs_assembly.timeline import MusicBed


def test_normalization_collapses_the_step_between_neighbours() -> None:
    """The reference clips span more than 20 LU. After per-item gain they sit on one target, so
    the step across every join is zero."""
    measured = (-8.8, -30.1, -14.0, -21.2)
    plan = plan_ambience(measured, target_lufs=-20.0)
    assert plan.max_step_before_lu == pytest.approx(21.3, abs=0.05)
    assert plan.max_step_after_lu == pytest.approx(0.0, abs=1e-9)
    assert plan.audible_jumps_before == 3
    assert plan.audible_jumps_after == 0


def test_gain_is_clamped_and_the_clamp_is_reported_not_hidden() -> None:
    """A near-silent clip is left quiet rather than lifted by +40 dB of hiss, and the caller is
    told which items were clamped so the report can say so."""
    plan = plan_ambience((-60.0, -20.0), target_lufs=-20.0)
    assert plan.gains_db[0] == MAX_GAIN_DB
    assert plan.clamped == (0,)
    # Clamped items keep a residual step, which is honest: the film really does still have one.
    assert plan.max_step_after_lu == pytest.approx(28.0, abs=1e-9)


def test_an_item_with_no_audio_contributes_no_step() -> None:
    """A still between two clips creates no ambience jump. Treating its missing measurement as
    -70 LUFS would make a film with an end card score worse than the same film without one."""
    plan = plan_ambience((-20.0, None, -20.5), target_lufs=-20.0)
    assert plan.gains_db[1] == 0.0
    assert plan.max_step_before_lu == pytest.approx(0.5, abs=1e-9)
    assert plan.audible_jumps_before == 0


def test_a_single_measurable_item_has_no_steps_at_all() -> None:
    plan = plan_ambience((-31.0,))
    assert plan.max_step_before_lu == 0.0
    assert plan.max_step_after_lu == 0.0


def test_the_audible_threshold_is_the_one_the_docstring_claims() -> None:
    assert AUDIBLE_STEP_LU == 3.0
    plan = plan_ambience((-20.0, -22.9), target_lufs=-20.0)
    assert plan.audible_jumps_before == 0, "2.9 LU is below the threshold"
    plan = plan_ambience((-20.0, -23.1), target_lufs=-20.0)
    assert plan.audible_jumps_before == 1


def test_item_audio_is_trimmed_in_samples_so_the_cut_is_frame_accurate() -> None:
    """At 48 kHz and 24 fps a frame is exactly 2000 samples. Trimming by seconds would round;
    trimming by samples cannot."""
    chain = item_audio_chain(
        input_index=3,
        src_in=70,
        length=109,
        fps=24,
        gain_db=-4.5,
        has_audio=True,
        label="a3",
    )
    assert "atrim=start_sample=140000:end_sample=358000" in chain
    assert "volume=-4.500dB" in chain
    assert chain.endswith("[a3]")
    assert "acrossfade" not in chain, "a crossfade would shift sync against the picture"


def test_a_silent_item_becomes_silence_of_exactly_the_right_length() -> None:
    """`concat=a=1` needs every segment to have audio. A missing stream does not fail loudly —
    it shortens the film's audio against its picture."""
    chain = item_audio_chain(
        input_index=5, src_in=0, length=48, fps=24, gain_db=0.0, has_audio=False, label="a5"
    )
    assert chain.startswith("anullsrc=")
    assert "d=2.000000" in chain
    assert chain.endswith("[a5]")


def test_a_sample_rate_that_does_not_divide_by_the_frame_rate_is_refused() -> None:
    with pytest.raises(ValueError, match="frame-accurate"):
        item_audio_chain(
            input_index=0, src_in=0, length=10, fps=7, gain_db=0.0, has_audio=True, label="a"
        )


def test_the_music_bed_is_delayed_gained_faded_and_pinned_to_the_films_length() -> None:
    bed = MusicBed(
        source="song.mp3", start_frame=730, gain_db=-13.0, duck_db=-6.0, fade_out_frames=48
    )
    chain = music_chain(bed, input_index=25, fps=24, total_frames=4215, label="bed")
    assert "adelay=30417:all=1" in chain, "730 frames at 24 fps is 30.417 s"
    assert "volume=-13.000dB" in chain
    assert "afade=t=out:st=173.625000:d=2.000000" in chain
    assert "atrim=end_sample=8430000" in chain, "4215 frames x 2000 samples"


def test_ducking_uses_a_sidechain_and_zero_duck_skips_the_compressor_entirely() -> None:
    ducked = mix_chain(
        ambience="afilm", music="bed", duck_db=-6.0, out="amixed", total_frames=100, fps=24
    )
    assert "sidechaincompress" in ducked
    assert "asplit=2" in ducked, "the ambience is both mixed and used as the key"
    assert "normalize=0" in ducked, "amix's default normalisation would halve every level"

    flat = mix_chain(
        ambience="afilm", music="bed", duck_db=0.0, out="amixed", total_frames=100, fps=24
    )
    assert "sidechaincompress" not in flat
    assert flat.endswith("[amixed]")
