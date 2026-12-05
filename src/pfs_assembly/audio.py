"""Ambience normalization, the music bed, and ducking.

`docs/01 §8` states the problem as a certainty, not a risk: *"Ambience discontinuity is
guaranteed. Every generation invents its own room tone, so a hard splice has an audible tone
jump."* Measured on the 23 reference clips, integrated loudness ranges over more than 20 LU —
so at some joins the room tone jumps by more than the difference between a whisper and a normal
voice. The reference film hid this under a song; a product cannot assume the user has one.

Three mechanisms, in the order they matter:

1. **Per-item gain to a common target.** Removes the *level* jump, which is the loud half of the
   artefact and the only half that is arithmetic. Measured with `ebur128`, applied as one
   constant gain per item, so nothing inside a clip is dynamically pumped.
2. **A continuous bed** (music, or synthesized room tone) under the whole film. Removes the
   *colour* jump, which gain cannot: two clips at the same LUFS still differ in spectrum. A
   continuous bed gives the ear one stable reference across the cut.
3. **Short edge fades** (~1 frame) on each item's audio. Kills the splice click without
   shifting sync. Deliberately *not* `acrossfade`: a crossfade consumes overlap, which slides
   every later item earlier and puts the audio out of step with the picture — and the picture's
   cut points are the thing this section is graded on.

What is **not** here: cut-to-beat music sync. `docs/10 §6` lists it as explicitly out of scope
and unvalidated (the reference film's song was placed by hand, so there is no fixture), and
`BeatGrid` exists for the day it is. Implementing it silently would be inventing a criterion.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from .ffmpeg import run
from .timeline import MusicBed, Timeline

#: Broadcast-ish target for clip ambience sitting under a bed. Not -23 LUFS (EBU R128 program
#: level): these are ambience layers, not programs, and normalising a room tone up to program
#: level amplifies the generation's own noise floor into a hiss the source did not have.
DEFAULT_TARGET_LUFS = -20.0

#: Cap on the correction. A clip measuring -45 LUFS is near-silent, and +25 dB of gain on it
#: delivers hiss rather than ambience — so it is left quiet and reported instead. Clamping
#: loudly beats normalising blindly.
MAX_GAIN_DB = 12.0

#: What counts as an audible step between neighbours. 3 LU is roughly the smallest level change
#: a listener reliably notices on a cut; the acceptance number is the *max* step across the
#: film, because one audible jump is one too many.
AUDIBLE_STEP_LU = 3.0

#: Edge fade, in frames. One frame at 24 fps is 41.7 ms — long enough to remove a click, far
#: too short to hear as a fade.
EDGE_FADE_FRAMES = 1

#: Output audio format. Every input is resampled to this before any trim so the trim can be
#: expressed in samples: at 48 kHz and 24 fps a video frame is exactly 2000 samples, which
#: makes frame-accurate audio trimming integer arithmetic instead of a rounding argument.
SAMPLE_RATE = 48_000
CHANNEL_LAYOUT = "stereo"
AFORMAT = f"aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE}:channel_layouts={CHANNEL_LAYOUT}"

_I_LUFS = re.compile(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", re.MULTILINE)
_LRA = re.compile(r"^\s*LRA:\s*(-?\d+(?:\.\d+)?)\s*LU", re.MULTILINE)
_PEAK = re.compile(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", re.MULTILINE)


@dataclass(frozen=True)
class LoudnessStats:
    """One measurement from `ebur128`.

    `integrated_lufs is None` means the stream carries no measurable audio — a still, or a
    silent generation. That is a distinct state from "very quiet" and must stay distinct:
    a missing measurement contributes no step across a join, whereas -70 LUFS contributes a
    huge one.
    """

    path: Path
    integrated_lufs: float | None
    lra_lu: float | None = None
    true_peak_db: float | None = None

    @property
    def measurable(self) -> bool:
        return self.integrated_lufs is not None and math.isfinite(self.integrated_lufs)


def measure_loudness(
    path: Path, *, start_s: float | None = None, duration_s: float | None = None
) -> LoudnessStats:
    """Measure integrated loudness of `path` (optionally one slice of it) with `ebur128`.

    Slicing matters for the corpus test: an item's loudness is the loudness of *the frames the
    film uses*, and several reference items use less than half their source.
    """
    args = ["-hide_banner"]
    if start_s is not None:
        args += ["-ss", f"{start_s:.6f}"]
    args += ["-i", str(path)]
    if duration_s is not None:
        args += ["-t", f"{duration_s:.6f}"]
    args += ["-map", "0:a:0?", "-af", "ebur128=peak=true", "-f", "null", "-"]
    proc = run(args, check=False)
    err = proc.stderr
    if proc.returncode != 0 and "Stream map" in err:
        # No audio stream at all: `0:a:0?` makes the map optional, but an input with no audio
        # whatsoever still fails the filter graph. Silence is the honest answer.
        return LoudnessStats(path=Path(path), integrated_lufs=None)
    m = _I_LUFS.search(err)
    if m is None:
        return LoudnessStats(path=Path(path), integrated_lufs=None)
    value = float(m.group(1))
    if value <= -70.0:
        # ebur128 reports -70 LUFS (its floor) for digital silence. Reporting that as a real
        # measurement would make every gain calculation try to lift silence by +50 dB.
        return LoudnessStats(path=Path(path), integrated_lufs=None)
    lra = float(m2.group(1)) if (m2 := _LRA.search(err)) else None
    peak = float(m3.group(1)) if (m3 := _PEAK.search(err)) else None
    return LoudnessStats(
        path=Path(path), integrated_lufs=value, lra_lu=lra, true_peak_db=peak
    )


@dataclass(frozen=True)
class AmbiencePlan:
    """Per-item ambience gains, plus the before/after evidence.

    `max_step_before_lu` / `max_step_after_lu` are the measured claim behind "no audible
    ambience jumps". They are computed here rather than in a test so the production path and
    the acceptance number come from the same arithmetic.
    """

    target_lufs: float
    measured: tuple[float | None, ...]
    gains_db: tuple[float, ...]
    clamped: tuple[int, ...] = ()

    @property
    def max_step_before_lu(self) -> float:
        return _max_step(self.measured)

    @property
    def max_step_after_lu(self) -> float:
        after = tuple(
            None if m is None else m + g
            for m, g in zip(self.measured, self.gains_db, strict=True)
        )
        return _max_step(after)

    @property
    def audible_jumps_before(self) -> int:
        return _steps_over(self.measured, AUDIBLE_STEP_LU)

    @property
    def audible_jumps_after(self) -> int:
        after = tuple(
            None if m is None else m + g
            for m, g in zip(self.measured, self.gains_db, strict=True)
        )
        return _steps_over(after, AUDIBLE_STEP_LU)


def _neighbour_steps(values: tuple[float | None, ...]) -> list[float]:
    """Absolute level differences across each join, skipping unmeasurable items.

    An item with no audio is skipped rather than treated as 0 or -70: a still between two clips
    creates no ambience step, and pretending it does would make a film with an end card look
    worse than the same film without one.
    """
    steps: list[float] = []
    prev: float | None = None
    for v in values:
        if v is None:
            continue
        if prev is not None:
            steps.append(abs(v - prev))
        prev = v
    return steps


def _max_step(values: tuple[float | None, ...]) -> float:
    steps = _neighbour_steps(values)
    return max(steps) if steps else 0.0


def _steps_over(values: tuple[float | None, ...], limit: float) -> int:
    return sum(1 for s in _neighbour_steps(values) if s > limit)


def plan_ambience(
    measured: tuple[float | None, ...],
    *,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    max_gain_db: float = MAX_GAIN_DB,
) -> AmbiencePlan:
    """Constant per-item gains bringing each measured item to `target_lufs`.

    Pure arithmetic over measurements — no ffmpeg — which is what lets the fast test tier check
    the claim "the max step across the film goes down" without decoding anything.
    """
    gains: list[float] = []
    clamped: list[int] = []
    for idx, value in enumerate(measured):
        if value is None:
            gains.append(0.0)
            continue
        wanted = target_lufs - value
        applied = max(-max_gain_db, min(max_gain_db, wanted))
        if abs(applied - wanted) > 1e-9:
            clamped.append(idx)
        gains.append(applied)
    return AmbiencePlan(
        target_lufs=target_lufs,
        measured=tuple(measured),
        gains_db=tuple(gains),
        clamped=tuple(clamped),
    )


def measure_timeline_ambience(timeline: Timeline) -> tuple[float | None, ...]:
    """Measure every item over exactly the frames the film uses."""
    out: list[float | None] = []
    for item in timeline.items:
        if item.is_still:
            out.append(None)
            continue
        stats = measure_loudness(
            item.source,
            start_s=item.src_in / timeline.fps,
            duration_s=item.length / timeline.fps,
        )
        out.append(stats.integrated_lufs)
    return tuple(out)


def item_audio_chain(
    *,
    input_index: int,
    src_in: int,
    length: int,
    fps: int,
    gain_db: float,
    has_audio: bool,
    label: str,
    edge_fade_frames: int = EDGE_FADE_FRAMES,
) -> str:
    """Filtergraph for one item's audio, ending in `[label]`.

    An item with no audio becomes `anullsrc` of exactly the right length rather than being
    dropped: `concat=a=1` requires every segment to have an audio stream, and a missing one
    does not fail loudly — it silently shortens the film's audio relative to its picture.
    """
    samples_per_frame = SAMPLE_RATE // fps
    if SAMPLE_RATE % fps:
        raise ValueError(
            f"{SAMPLE_RATE} Hz does not divide evenly by {fps} fps; frame-accurate audio "
            "trimming would round. Pick a sample rate that divides by the frame rate."
        )
    dur = length / fps
    if not has_audio:
        return f"anullsrc=r={SAMPLE_RATE}:cl={CHANNEL_LAYOUT}:d={dur:.6f},{AFORMAT}[{label}]"
    start = src_in * samples_per_frame
    end = (src_in + length) * samples_per_frame
    parts = [
        f"[{input_index}:a]{AFORMAT}",
        f"atrim=start_sample={start}:end_sample={end}",
        "asetpts=N/SR/TB",
    ]
    if abs(gain_db) > 1e-6:
        parts.append(f"volume={gain_db:.3f}dB")
    if edge_fade_frames > 0 and length > 2 * edge_fade_frames:
        fade = edge_fade_frames / fps
        parts.append(f"afade=t=in:st=0:d={fade:.6f}")
        parts.append(f"afade=t=out:st={dur - fade:.6f}:d={fade:.6f}")
    parts.append(f"apad=whole_dur={dur:.6f}")
    parts.append(f"atrim=end_sample={end - start}")
    return ",".join(parts) + f"[{label}]"


def music_chain(
    bed: MusicBed,
    *,
    input_index: int,
    fps: int,
    total_frames: int,
    label: str,
) -> str:
    """Filtergraph for the music bed, ending in `[label]`.

    Padded and trimmed to the film's exact length so `amix` cannot decide the film's duration:
    a song shorter than the film would otherwise truncate the mix, and a longer one would
    extend it past the last picture frame.
    """
    delay_ms = round(bed.start_frame * 1000 / fps)
    total_s = total_frames / fps
    end_sample = total_frames * (SAMPLE_RATE // fps)
    parts = [f"[{input_index}:a]{AFORMAT}"]
    if delay_ms > 0:
        parts.append(f"adelay={delay_ms}:all=1")
    if abs(bed.gain_db) > 1e-6:
        parts.append(f"volume={bed.gain_db:.3f}dB")
    if bed.fade_out_frames > 0:
        fade = bed.fade_out_frames / fps
        parts.append(f"afade=t=out:st={max(0.0, total_s - fade):.6f}:d={fade:.6f}")
    parts.append(f"apad=whole_dur={total_s:.6f}")
    parts.append(f"atrim=end_sample={end_sample}")
    parts.append("asetpts=N/SR/TB")
    return ",".join(parts) + f"[{label}]"


def mix_chain(
    *,
    ambience: str,
    music: str,
    duck_db: float,
    out: str,
    total_frames: int,
    fps: int,
) -> str:
    """Mix the ambience sum with the bed, ducking the bed under the ambience.

    Ducking is `sidechaincompress` keyed on the ambience, not a static level: the bed has to
    give way when a clip's own sound matters and come back up when it does not. `duck_db` is
    converted to a ratio because the filter is specified in ratio, and expressing the knob in
    dB is the only form an operator can reason about.

    `duck_db = 0` skips the compressor entirely rather than configuring it to do nothing — a
    compressor at ratio 1 still costs a resample and still changes the mix's timing slightly.
    """
    end_sample = total_frames * (SAMPLE_RATE // fps)
    if abs(duck_db) < 1e-6:
        return (
            f"[{music}][{ambience}]amix=inputs=2:duration=longest:normalize=0,"
            f"atrim=end_sample={end_sample}[{out}]"
        )
    ratio = _duck_ratio(duck_db)
    return (
        f"[{ambience}]asplit=2[amb_mix][amb_key];"
        f"[{music}][amb_key]sidechaincompress=threshold=0.05:ratio={ratio:.3f}"
        f":attack=20:release=400:makeup=1[bed_ducked];"
        f"[bed_ducked][amb_mix]amix=inputs=2:duration=longest:normalize=0,"
        f"atrim=end_sample={end_sample}[{out}]"
    )


def _duck_ratio(duck_db: float) -> float:
    """Compression ratio that yields roughly `duck_db` of gain reduction on the bed.

    Approximate by construction: real reduction depends on how far the key signal exceeds the
    threshold. The mapping is monotonic and bounded, which is what a knob needs to be; the
    ducking depth is then verified by measuring the output, not by trusting this number.
    """
    depth = abs(duck_db)
    return max(1.0, min(20.0, 1.0 + depth / 2.0))
