"""Join auto-repair: the geometric and photometric fix a human did by hand in the reference film.

`docs/01 §2` proposes this as a *hypothesis*, and is explicit that it is unvalidated: generate all
pairs in parallel from uploaded anchors, then repair each join in assembly instead of paying for a
chained regeneration. `docs/10` grades it as **AC-M1-03b**, optional and gated — *"until this
passes, chaining stays the default"*.

The hypothesis is not a guess, though, and the evidence is inside `Dairyco-2026.kdenlive`. Its only
video effects are seven `frei0r.scale0tilt` filters, and they sit on **exactly** the clips that
were generated unchained — `clip_05`, `clip_06` (both halves), `clip_07`, `clip_08`, `clip_09`
and `segment_03`. Every chained clip from `clip_10` onward carries none. The values are small
horizontal scale-ups with a matching horizontal offset:

| Clip | Scale X | Tilt X | Ramp |
|---|---|---|---|
| clip_05 | 1.010 | -0.00625 | constant |
| clip_06 | 1.020 | -0.00781 | constant |
| clip_07 | 1.030 | -0.01406 | decays to identity by 5.58 s |
| clip_08 | 1.010 | -0.00781 | constant |
| clip_09 | 1.020 | -0.01406 | decays to identity by 3.75 s |

(`Scale X` is stored around 0.5 = unity, so 0.505 is a 1% widening.) That is the user's complaint
in numbers — *"each one was slightly missing a few pixels in the width to be perfectly aligned to
the end frame of the previous video"* — and two of the five are already the decaying ramp this
module emits. So the shape of the fix is measured, not invented; what is unvalidated is whether
estimating it automatically reaches the same result.

**This is off by default.** `plan_timeline` does not call it, and `Item.repair` is None unless a
caller sets it. Chaining stays the default until AC-M1-03b is measured green.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

#: Search bounds. The reference repairs are 1-3% horizontal; ±5% is generous enough to cover
#: them with room to spare, and narrow enough that a *wrong* estimate stays invisible rather
#: than distorting a face. A join needing more than 5% is not a framing mismatch — it is
#: different content, and `docs/01 §2` step 3 says those get regenerated, not warped.
MAX_SCALE = 0.05
#: Translation bounds as a fraction of frame size, same reasoning.
MAX_SHIFT = 0.03

#: How long the correction takes to decay to identity. The two ramped reference repairs decay
#: over 3.75 s and 5.58 s; 3 s is the conservative end of that, and a ramp is used at all so the
#: geometry matches at the join (where it is compared) and is untouched by the time the shot has
#: moved on.
DEFAULT_RAMP_S = 3.0


@dataclass(frozen=True)
class JoinRepair:
    """A measured correction for one join, plus the evidence it helped.

    `join_before` / `join_after` are QC metric 1's mean absolute difference over the join, so the
    numbers are directly comparable with the corpus's 12.02 / 12.94 unchained and 2.6-3.7 chained
    joins. `improved` is what AC-M1-03b grades.
    """

    scale_x: float = 1.0
    scale_y: float = 1.0
    shift_x: float = 0.0
    shift_y: float = 0.0
    brightness_delta: float = 0.0
    ramp_s: float = DEFAULT_RAMP_S
    join_before: float = 0.0
    join_after: float = 0.0

    @property
    def is_identity(self) -> bool:
        return (
            abs(self.scale_x - 1.0) < 1e-4
            and abs(self.scale_y - 1.0) < 1e-4
            and abs(self.shift_x) < 1e-4
            and abs(self.shift_y) < 1e-4
            and abs(self.brightness_delta) < 0.5
        )

    @property
    def improvement(self) -> float:
        return self.join_before - self.join_after

    @property
    def improved(self) -> bool:
        return self.join_after < self.join_before


def apply_repair(frame: np.ndarray, repair: JoinRepair) -> np.ndarray:
    """Warp one greyscale frame by `repair`, in numpy.

    This is the estimator's own model of what the ffmpeg filter will do. Keeping it here — and
    measuring the estimate through it — means the reported improvement is a real measurement of
    the correction, not a claim about a filter string nobody evaluated. `repair_filter` renders
    the same transform for ffmpeg, and the corpus test compares the two.
    """
    h, w = frame.shape
    src = frame.astype(np.float32)
    # Sample the source at the corrected coordinates: zooming the picture by scale_x means
    # reading a narrower slice of the source and stretching it, so the source coordinate for
    # output column x runs at 1/scale.
    xs = (np.arange(w, dtype=np.float32) - w / 2) / repair.scale_x + w / 2 - repair.shift_x * w
    ys = (np.arange(h, dtype=np.float32) - h / 2) / repair.scale_y + h / 2 - repair.shift_y * h
    xi = np.clip(np.round(xs).astype(np.int32), 0, w - 1)
    yi = np.clip(np.round(ys).astype(np.int32), 0, h - 1)
    out = src[np.ix_(yi, xi)] + repair.brightness_delta
    return np.clip(out, 0, 255)


def estimate_join_repair(
    prev_last: np.ndarray,
    first: np.ndarray,
    *,
    ramp_s: float = DEFAULT_RAMP_S,
    coarse_steps: int = 5,
) -> JoinRepair:
    """Estimate the correction that best aligns `first` onto `prev_last`.

    A coarse-to-fine search over (scale_x, scale_y, shift_x, shift_y), then a single photometric
    offset, minimising exactly the metric the result is graded on. Direct search rather than
    phase correlation or optical flow: the parameter space is four bounded dimensions and the
    objective *is* the acceptance metric, so searching it optimises the number that matters
    instead of a proxy that correlates with it.

    Brightness and geometry are **separated**, never searched jointly. The mean offset is removed
    first, because it is exact arithmetic and leaving it in corrupts the geometric search: on a
    frame that is uniformly 12 levels darker, a spurious 2% warp reduces the mean absolute
    difference (it slides bright regions over dark ones) and the search happily takes it —
    measured, that produced a warp that was not there and left a third of the real offset behind.
    Geometry is then fitted on the offset-free pair, and the final offset is re-measured on the
    warped result. Fitting them together in one objective has the same failure in reverse:
    dimming a whole frame to average away an edge mismatch scores better and looks worse.
    """
    if prev_last.shape != first.shape:
        raise ValueError(f"frames differ in shape: {prev_last.shape} vs {first.shape}")
    target = prev_last.astype(np.float32)
    source = first.astype(np.float32)
    before = float(np.abs(source - target).mean())

    dc = float(target.mean() - source.mean())
    levelled = np.clip(source + dc, 0, 255)

    best = JoinRepair(ramp_s=ramp_s, join_before=before, join_after=before)
    best_score = float(np.abs(levelled - target).mean())

    scale_span, shift_span = MAX_SCALE, MAX_SHIFT
    centre = (1.0, 1.0, 0.0, 0.0)
    for _ in range(3):  # three refinement rounds, each halving the span
        sx_vals = _around(centre[0], scale_span, coarse_steps)
        sy_vals = _around(centre[1], scale_span, coarse_steps)
        dx_vals = _around(centre[2], shift_span, coarse_steps)
        dy_vals = _around(centre[3], shift_span, coarse_steps)
        for sx in sx_vals:
            for sy in sy_vals:
                for dx in dx_vals:
                    for dy in dy_vals:
                        candidate = JoinRepair(
                            scale_x=sx, scale_y=sy, shift_x=dx, shift_y=dy, ramp_s=ramp_s
                        )
                        warped = apply_repair(levelled, candidate)
                        score = float(np.abs(warped - target).mean())
                        if score < best_score - 1e-6:
                            best_score = score
                            best = candidate
        centre = (best.scale_x, best.scale_y, best.shift_x, best.shift_y)
        scale_span /= 2
        shift_span /= 2

    geometric = JoinRepair(
        scale_x=best.scale_x,
        scale_y=best.scale_y,
        shift_x=best.shift_x,
        shift_y=best.shift_y,
        ramp_s=ramp_s,
    )
    warped = apply_repair(first, geometric)
    brightness = float(target.mean() - warped.mean())
    final = JoinRepair(
        scale_x=geometric.scale_x,
        scale_y=geometric.scale_y,
        shift_x=geometric.shift_x,
        shift_y=geometric.shift_y,
        brightness_delta=brightness,
        ramp_s=ramp_s,
        join_before=before,
        join_after=float(
            np.abs(apply_repair(first, _with_brightness(geometric, brightness)) - target).mean()
        ),
    )
    return final if final.join_after <= before else JoinRepair(
        ramp_s=ramp_s, join_before=before, join_after=before
    )


def _with_brightness(repair: JoinRepair, delta: float) -> JoinRepair:
    return JoinRepair(
        scale_x=repair.scale_x,
        scale_y=repair.scale_y,
        shift_x=repair.shift_x,
        shift_y=repair.shift_y,
        brightness_delta=delta,
        ramp_s=repair.ramp_s,
    )


def _around(centre: float, span: float, steps: int) -> list[float]:
    if steps <= 1:
        return [centre]
    return [centre - span + 2 * span * i / (steps - 1) for i in range(steps)]


def repair_filter(repair: JoinRepair, *, width: int, height: int) -> str:
    """The ffmpeg filter chain applying `repair`, decaying to identity over `ramp_s`.

    `crop` with `eval=frame` is what makes the ramp possible: its width, height and offsets are
    re-evaluated per frame, so `t` can appear in them. `scale` back to the master size afterwards
    — the crop is what zooms, the scale is what restores the geometry.

    The decay is linear in `t` and clamped at both ends, so the first frame carries the full
    correction (that is the frame the join is measured on) and everything after `ramp_s` is
    untouched original footage. An exponential decay was considered and rejected: it never quite
    reaches identity, so a 15-second clip would carry a residual warp for its whole length.
    """
    if repair.is_identity:
        return ""
    ramp = f"max(0,1-t/{repair.ramp_s:.4f})"
    parts: list[str] = []
    if abs(repair.scale_x - 1.0) > 1e-4 or abs(repair.scale_y - 1.0) > 1e-4 or (
        abs(repair.shift_x) > 1e-4 or abs(repair.shift_y) > 1e-4
    ):
        # Crop a window that starts at 1/scale of the frame and grows back to the full frame.
        sx = f"(1+({repair.scale_x - 1.0:.6f})*{ramp})"
        sy = f"(1+({repair.scale_y - 1.0:.6f})*{ramp})"
        cw = f"iw/{sx}"
        ch = f"ih/{sy}"
        # Offset in *source* pixels, also decaying. Positive shift_x moves the picture right, so
        # the crop window moves left.
        ox = f"(iw-{cw})/2-({repair.shift_x:.6f})*iw*{ramp}"
        oy = f"(ih-{ch})/2-({repair.shift_y:.6f})*ih*{ramp}"
        parts.append(f"crop=w='{cw}':h='{ch}':x='{ox}':y='{oy}':eval=frame")
        parts.append(f"scale={width}:{height}:flags=bicubic")
    if abs(repair.brightness_delta) > 0.5:
        # `eq=brightness` is in [-1, 1] over the full range, so a luma step of N/255 maps to
        # N/255 here. Ramped with the same expression so picture and level converge together.
        level = repair.brightness_delta / 255.0
        parts.append(f"eq=brightness='({level:.6f})*{ramp}':eval=frame")
    return ",".join(parts)
