"""Every threshold in one place, each with the measurement that produced it.

These are **measurements from the reference project**, not tuning knobs (`CLAUDE.md`). The
analysis basis is load-bearing and is stated here because a threshold without its
measurement basis is a magic number: motion is measured on greyscale frames decoded at
`fps=6` and scaled to 320x180. That basis reproduces the documented mean motion of clip_14
to 13.19 vs the recorded 13.20 — change the scale and every motion number moves.
"""

from __future__ import annotations

#: Decode basis. Do not change without re-deriving every motion/luma threshold below.
ANALYSIS_FPS = 6
ANALYSIS_WIDTH = 320
ANALYSIS_HEIGHT = 180

# --- Metric 1: join -----------------------------------------------------------------
#: Chained joins measured 2.17-3.35 on the reference film; unchained ones 8.85-15.21.
JOIN_MAX = 4.0

# --- Metric 2: brightness drift ----------------------------------------------------
#: Chained drift measured -1.07 to -2.59 across the six chained pairs in the corpus;
#: unchained -6.2.
#:
#: Set at 2.8 by S1's ruling on `docs/ccr/qc-brightness-drift-threshold.md`. The earlier
#: `< 2.5` was a transcription error against the evidence column in `docs/04 §2`, which
#: recorded good chained clips at -1.4 to -2.7 — so the pass condition excluded part of its
#: own good range, and two pairs the user shipped (-2.55, -2.59) failed it. At 2.8 the
#: threshold still separates chained from unchained by a factor of 2.2, so the metric keeps
#: its job.
BRIGHTNESS_DRIFT_MAX = 2.8

# --- Metric 3: freeze --------------------------------------------------------------
#: A motion sample below this is indistinguishable from a held frame.
FREEZE_SAMPLE_MAX = 2.0
#: clip_13's frozen tail produced 11 such samples (1.9s); clip_14's produced 16 (2.7s).
#: Clean clips produce 0.
FREEZE_SAMPLE_COUNT_MAX = 4

# --- Metric 4: mean motion ---------------------------------------------------------
#: 13.19 for the 41%-frozen clip_14 vs 25.7-32.7 for clean clips.
MEAN_MOTION_MIN = 15.0

# --- Metric 5: dissolve ------------------------------------------------------------
#: Peak simultaneous edge-correlation with BOTH anchors across the mid window.
#: Measured: clip_12 (confetti cross-dissolve) 0.251; every accepted clip <= 0.086.
DISSOLVE_COPRESENCE_MAX = 0.15
#: Fraction of the clip trimmed off each end before looking for a blend.
DISSOLVE_MID_WINDOW_TRIM = 0.15

# --- Metric 6 / 6b: coverage -------------------------------------------------------
#: BRIGHT occluders only. Cloth peaked 214.1, the working milk pour 204.1; the milk that
#: never rendered peaked 118.1.
COVERAGE_BRIGHT_PEAK_MIN = 200.0
#: 6b, for vapour and dark occluders: NO brightness threshold. clip_22c's cloud peaks at
#: 197.5 here (recorded 201) and is CORRECT -- judged on progressive build-up instead.
#: Fraction of steps up to the peak that must be non-decreasing.
COVERAGE_BUILD_MIN = 0.60
#: The occluder region must actually grow, not merely wobble at its starting size.
COVERAGE_BUILD_RISE_MIN = 0.10
#: Tolerance around a frame's modal luma when measuring the occluder region.
COVERAGE_REGION_TOLERANCE = 18.0

# --- Metric 7: object lock ---------------------------------------------------------
#: clip_23b's locked emblem held its centroid to a std of 0.018px over 1.42s.
OBJECT_LOCK_CENTROID_STD_MAX = 0.5
#: Area may not vary by more than this fraction of its mean across the locked span.
OBJECT_LOCK_AREA_STD_FRACTION_MAX = 0.002
#: A lock claim shorter than this is not a lock.
OBJECT_LOCK_MIN_SPAN_S = 0.5

# --- Metric 8: landing -------------------------------------------------------------
#: Informational only, and irrelevant when chaining: 12-18 is normal. Recorded so the
#: escalation path can show it, never used to fail a clip.
LANDING_REPORT_ONLY = True

# --- Metric 11: dead hold ----------------------------------------------------------
DEAD_HOLD_DARK_MAX_LUMA = 16.0
DEAD_HOLD_BRIGHT_MIN_LUMA = 240.0
#: A frame is *dead* only if it is also near-featureless. Without this the end card --
#: bright (luma 249) but full of content (spatial std 28) -- reads as 1.67s of dead hold.
#: Genuinely blank frames measured a spatial std of 0.2-11.2; the end card 17.9-29.2.
DEAD_HOLD_MAX_SPATIAL_STD = 16.0
#: clip_16b held 0.67s of full black and was accepted as degrading.
DEAD_HOLD_MAX_S = 0.25

# --- Severity escalation ------------------------------------------------------------
#: A cosmetic metric this many times past its threshold is no longer cosmetic.
EXTREME_MULTIPLIER = 2.0

# --- Repair budget ------------------------------------------------------------------
#: `docs/04 §4`. Both configurable, both enforced by the credit system.
MAX_REPAIRS_PER_CLIP = 3
MAX_SPEND_MULTIPLIER = 3.0
