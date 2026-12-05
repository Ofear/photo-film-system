"""Shared image primitives. Pure numpy, no I/O.

Kept in one place because two metrics that measure "similarity" differently will disagree
about the same clip, and the disagreement will be invisible.
"""

from __future__ import annotations

import numpy as np


def edge_magnitude(frame: np.ndarray) -> np.ndarray:
    """Gradient magnitude. Comparing edges rather than pixels makes similarity robust to
    the exposure differences that separate two photographs of the same room."""
    gy, gx = np.gradient(frame.astype(np.float32))
    return np.hypot(gx, gy)


def normalized_correlation(a: np.ndarray, b: np.ndarray) -> float:
    """Zero-mean normalized cross-correlation of two equally shaped arrays.

    Returns 0.0 when either input is constant: a featureless frame correlates with nothing,
    which is the right answer rather than an error.
    """
    if a.shape != b.shape:
        raise ValueError(f"shape mismatch: {a.shape} vs {b.shape}")
    av = a.astype(np.float64).ravel()
    bv = b.astype(np.float64).ravel()
    av = av - av.mean()
    bv = bv - bv.mean()
    denom = float(np.sqrt((av * av).sum() * (bv * bv).sum()))
    if denom == 0.0:
        return 0.0
    return float((av * bv).sum() / denom)


def structural_similarity(frame: np.ndarray, anchor: np.ndarray) -> float:
    """How much of `anchor`'s structure is present in `frame`, in [-1, 1]."""
    return normalized_correlation(edge_magnitude(frame), edge_magnitude(anchor))


def mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Mean absolute difference on the 0-255 luma scale."""
    if a.shape != b.shape:
        raise ValueError(f"shape mismatch: {a.shape} vs {b.shape}")
    return float(np.abs(a.astype(np.float64) - b.astype(np.float64)).mean())


def modal_luma(frame: np.ndarray, *, bins: int = 32) -> float:
    """Centre of the frame's most populated luma bin -- the dominant surface's brightness."""
    hist, edges = np.histogram(frame, bins=bins, range=(0.0, 256.0))
    idx = int(np.argmax(hist))
    return float((edges[idx] + edges[idx + 1]) / 2.0)


def dominant_region_fraction(frame: np.ndarray, *, tolerance: float) -> float:
    """Fraction of the frame occupied by the dominant surface.

    This is metric 6b's primitive: it measures *how much of the lens is covered* with no
    reference to brightness at all, which is exactly why a vapour occluder peaking at 197
    is judged correctly while a naive brightness threshold rejects it.
    """
    mode = modal_luma(frame)
    return float((np.abs(frame - mode) < tolerance).mean())


def longest_true_run(mask: np.ndarray) -> tuple[int, int]:
    """`(start, length)` of the longest run of True. `(0, 0)` when there is none."""
    best_start = best_len = cur_start = cur_len = 0
    for i, flag in enumerate(np.asarray(mask, dtype=bool)):
        if flag:
            if cur_len == 0:
                cur_start = i
            cur_len += 1
            if cur_len > best_len:
                best_len, best_start = cur_len, cur_start
        else:
            cur_len = 0
    return best_start, best_len


def mid_window(n: int, trim: float) -> tuple[int, int]:
    """`(start, stop)` of the middle of a series with `trim` cut from each end.

    Always returns a non-empty window so a short clip still gets measured.
    """
    if n <= 0:
        return 0, 0
    lo = int(n * trim)
    hi = max(int(n * (1.0 - trim)), lo + 1)
    return lo, min(hi, n)


def monotone_build(series: np.ndarray) -> tuple[float, int, float]:
    """Measure progressive build-up toward the series peak.

    Returns `(build_fraction, peak_index, rise_above_baseline)` where `build_fraction` is the
    share of steps up to the peak that do not fall back.

    This is the vapour test. A cloud fills the lens gradually; a naive peak threshold cannot
    tell that from a flat series that happens to touch a high value once.

    `rise_above_baseline` is measured against the series **median**, not against the first
    frame. Two reasons, both real: a noisy series whose baseline already sits near 1.0 has no
    room to build, yet frame-to-frame wobble can manufacture a rise off an unlucky first
    frame; and an occluder that is already partly in shot at frame 0 would otherwise
    under-report its growth. Real occluder passes measured 0.11-0.77 above their median.
    """
    s = np.asarray(series, dtype=np.float64)
    if s.size == 0:
        return 0.0, 0, 0.0
    peak = int(np.argmax(s))
    rise = float(s[peak] - np.median(s))
    if peak < 1:
        return 0.0, peak, rise
    steps = np.diff(s[: peak + 1])
    build = float((steps >= -0.01).mean())
    return build, peak, rise
