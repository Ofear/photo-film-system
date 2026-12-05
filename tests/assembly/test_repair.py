"""Join auto-repair, on synthetic warps. Pure numpy.

AC-M1-03b is optional and gated, so the bar here is narrow and honest: given a frame that has
been misframed by a known small amount, does the estimator recover enough of it to bring the join
score down, and does the filter string it emits describe the transform it measured?

The corpus test (`test_corpus.py`) is where it meets the real known-bad joins.
"""

from __future__ import annotations

import numpy as np
import pytest

from pfs_assembly.repair import (
    DEFAULT_RAMP_S,
    JoinRepair,
    apply_repair,
    estimate_join_repair,
    repair_filter,
)

from .conftest import synthetic_frames


def textured_frame(seed: int = 3, *, height: int = 72, width: int = 128) -> np.ndarray:
    """A frame with enough structure that a 2% misframe is measurable. Smooth gradients plus
    blobs: pure noise would make every candidate alignment score the same."""
    rng = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:height, 0:width]
    base = 90 + 50 * np.sin(xs / 9.0) + 30 * np.cos(ys / 7.0)
    for _ in range(12):
        cy, cx = rng.integers(0, height), rng.integers(0, width)
        base[max(0, cy - 5) : cy + 5, max(0, cx - 5) : cx + 5] += rng.uniform(-60, 60)
    return np.clip(base, 0, 255).astype(np.uint8)


def test_a_known_misframe_is_recovered_and_the_join_improves() -> None:
    """1.5% horizontal scale with a small offset — the size of correction the reference film's
    seven `frei0r.scale0tilt` filters actually carry."""
    target = textured_frame()
    misframed = apply_repair(target, JoinRepair(scale_x=1 / 1.015, shift_x=0.006)).astype(np.uint8)
    repair = estimate_join_repair(target, misframed)
    assert repair.improved
    assert repair.join_after < repair.join_before * 0.6, (
        f"{repair.join_before:.2f} -> {repair.join_after:.2f}"
    )
    assert repair.scale_x > 1.0, "the fix widens, as the reference repairs do"


def test_a_pure_brightness_step_is_corrected_photometrically() -> None:
    target = textured_frame()
    darker = np.clip(target.astype(np.int16) - 12, 0, 255).astype(np.uint8)
    repair = estimate_join_repair(target, darker)
    assert repair.brightness_delta == pytest.approx(12.0, abs=1.5)
    assert repair.join_after < 1.5, f"a flat offset should almost vanish: {repair.join_after:.2f}"


def test_two_identical_frames_produce_an_identity_repair() -> None:
    """A chained join is already aligned. Warping it anyway would make a good join worse."""
    frame = textured_frame()
    repair = estimate_join_repair(frame, frame)
    assert repair.is_identity
    assert repair.join_before == pytest.approx(0.0)
    assert repair_filter(repair, width=2560, height=1440) == ""


def test_unrelated_frames_are_never_made_worse() -> None:
    """Content that genuinely differs is not a framing mismatch — `docs/01 §2` step 3 sends those
    to a chained regeneration. The estimator's job here is to not make it worse."""
    a = synthetic_frames(1, seed=1)[0]
    b = synthetic_frames(1, seed=99)[0]
    repair = estimate_join_repair(a, b)
    assert repair.join_after <= repair.join_before + 1e-6


def test_mismatched_shapes_are_refused() -> None:
    with pytest.raises(ValueError, match="differ in shape"):
        estimate_join_repair(textured_frame(), textured_frame(height=36))


def test_the_filter_decays_to_identity_and_says_so_in_its_expression() -> None:
    """The correction has to be full-strength on the frame the join is measured on and gone by
    the time the shot has moved on. An exponential decay never reaches identity, so a 15-second
    clip would carry a residual warp for its whole length."""
    filt = repair_filter(
        JoinRepair(scale_x=1.02, shift_x=-0.008, brightness_delta=4.0, ramp_s=3.0),
        width=2560,
        height=1440,
    )
    assert "max(0,1-t/3.0000)" in filt
    assert "eval=frame" in filt, "without this, crop is evaluated once and there is no ramp"
    assert "scale=2560:1440" in filt, "the crop zooms; the scale restores the geometry"
    assert "eq=brightness=" in filt
    for banned in ("xfade", "blend", "fade=t="):
        assert banned not in filt


def test_a_brightness_only_repair_emits_no_geometric_filters() -> None:
    filt = repair_filter(JoinRepair(brightness_delta=6.0), width=640, height=360)
    assert "crop=" not in filt
    assert filt.startswith("eq=brightness=")


def test_the_default_ramp_matches_the_reference_repairs() -> None:
    """The two ramped repairs in `Dairyco-2026.kdenlive` decay over 3.75 s and 5.58 s; 3 s is the
    conservative end of that range."""
    assert DEFAULT_RAMP_S == 3.0
