"""Metrics 5, 6/6b, 7, 9 and 10."""

from __future__ import annotations

import numpy as np
import pytest

from pfs_contracts.domain import (
    BrightnessClass,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    OccluderKind,
    Severity,
)
from pfs_qc.inspector import vision_finding
from pfs_qc.metrics import (
    check_occluder_structure,
    copresence_series,
    is_exempt,
    longest_locked_span,
    measure_coverage,
    measure_dissolve,
    measure_object_lock,
    measure_output_safety,
    measure_text_integrity,
    occluder_region_series,
    track_region,
    uses_build_variant,
)
from pfs_qc.types import LockRegion, MetricName, Reason, reason_of

from .conftest import make_spec, synthetic_clip


# --- Metric 5: dissolve, structural arm --------------------------------------------
def test_a_scene_change_with_no_occluder_is_blocking():
    """clip_13's defect: no occluder at all, just a travelling hand.

    Caught with no decode at all, which matters because every repair is billed.
    """
    finding = check_occluder_structure(make_spec(occluder_kind=None))
    assert finding is not None
    assert reason_of(finding) is Reason.OCCLUDER_MISSING
    assert finding.severity is Severity.BLOCKING


@pytest.mark.parametrize("kind", [OccluderKind.PARTICLE, OccluderKind.LIGHT])
def test_an_occluder_that_cannot_occlude_is_blocking(kind: OccluderKind):
    """Confetti (clip_12) and a daylight bloom (clip_16): gaps and light are not matter."""
    finding = check_occluder_structure(make_spec(occluder_kind=kind))
    assert finding is not None
    assert reason_of(finding) is Reason.OCCLUDER_CANNOT_OCCLUDE


def test_partial_coverage_outside_a_hard_cut_is_blocking():
    finding = check_occluder_structure(make_spec(coverage=CoverageMode.PARTIAL))
    assert finding is not None
    assert reason_of(finding) is Reason.OCCLUDER_PARTIAL_COVERAGE


def test_a_hard_cut_needs_no_occluder():
    assert check_occluder_structure(make_spec(role=ClipRole.HARD_CUT, occluder_kind=None)) is None


def test_a_same_scene_clip_needs_no_occluder():
    # No scene change, nothing to hide.
    spec = make_spec(from_photo="img_a", to_photo="img_a", occluder_kind=None)
    assert check_occluder_structure(spec) is None


def test_a_sound_spec_passes_the_structural_arm():
    assert check_occluder_structure(make_spec()) is None


# --- Metric 5: dissolve, measured arm ----------------------------------------------
def _two_scenes(seed: int = 11) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    return (
        rng.uniform(0, 255, size=(180, 320)).astype(np.float32),
        rng.uniform(0, 255, size=(180, 320)).astype(np.float32),
    )


def test_copresence_is_high_for_a_literal_crossfade():
    a, b = _two_scenes()
    frames = np.stack([a * (1 - t) + b * t for t in np.linspace(0, 1, 21)])
    series = copresence_series(frames, a, b)
    assert series.max() > 0.3


def test_copresence_is_low_for_an_occluded_cut():
    a, b = _two_scenes()
    occluder = np.full((180, 320), 213.0, dtype=np.float32)
    frames = np.stack([a, a, occluder, occluder, occluder, b, b])
    assert copresence_series(frames, a, b).max() < 0.15


def test_dissolve_fails_on_a_measured_blend():
    a, b = _two_scenes()
    frames = np.stack([a * (1 - t) + b * t for t in np.linspace(0, 1, 21)])
    finding = measure_dissolve(frames, spec=make_spec(), from_anchor=a, to_anchor=b)
    assert not finding.passed
    assert reason_of(finding) is Reason.DISSOLVE_BLEND
    assert finding.severity is Severity.BLOCKING


def test_dissolve_passes_an_occluded_cut():
    a, b = _two_scenes()
    occluder = np.full((180, 320), 213.0, dtype=np.float32)
    frames = np.stack([a] * 4 + [occluder] * 4 + [b] * 4)
    assert measure_dissolve(frames, spec=make_spec(), from_anchor=a, to_anchor=b).passed


def test_dissolve_is_not_measurable_without_anchors():
    finding = measure_dissolve(synthetic_clip().frames, spec=make_spec())
    assert finding.suppressed
    assert reason_of(finding) is Reason.NOT_MEASURABLE


def test_the_structural_arm_wins_before_any_decode():
    # A banned occluder is decided without frames at all.
    finding = measure_dissolve(None, spec=make_spec(occluder_kind=OccluderKind.PARTICLE))
    assert not finding.passed
    assert reason_of(finding) is Reason.OCCLUDER_CANNOT_OCCLUDE


# --- Metric 6 / 6b: coverage -------------------------------------------------------
def test_vapour_routes_to_the_build_variant_even_when_labelled_bright():
    """**The canary.** A bright cloud is still a cloud.

    Routing on `brightness_class` alone sends a vapour occluder to the peak-brightness test
    and rejects the clip the reference user called "perfect".
    """
    spec = make_spec(occluder_kind=OccluderKind.VAPOUR, brightness=BrightnessClass.BRIGHT)
    assert uses_build_variant(spec)


def test_a_dark_occluder_routes_to_the_build_variant():
    assert uses_build_variant(make_spec(brightness=BrightnessClass.DARK))


def test_cloth_routes_to_the_peak_variant():
    assert not uses_build_variant(make_spec(occluder_kind=OccluderKind.CLOTH))


def test_motion_blur_is_exempt_from_coverage():
    # A whip pan has no occluder region to grow; it is structurally immune.
    assert is_exempt(make_spec(occluder_kind=OccluderKind.MOTION_BLUR))


def test_a_hard_cut_is_exempt_from_coverage():
    assert is_exempt(make_spec(role=ClipRole.HARD_CUT, occluder_kind=None))


def _covering_clip(peak: float, n: int = 24) -> np.ndarray:
    """A clip where a surface of brightness `peak` progressively fills the frame."""
    rng = np.random.default_rng(13)
    scene = rng.uniform(60, 160, size=(180, 320)).astype(np.float32)
    frames = []
    for i in range(n):
        frame = scene.copy()
        cut = int(320 * min(1.0, i / (n - 6)))
        frame[:, :cut] = peak
        frames.append(frame)
    return np.stack(frames)


def test_bright_coverage_passes_a_cloth_peak():
    frames = _covering_clip(214.0)
    finding = measure_coverage(frames, frames.mean(axis=(1, 2)), spec=make_spec())
    assert finding.passed
    assert finding.value > 200.0
    assert finding.detail["variant"] == 6.0


def test_bright_coverage_fails_a_prop_that_never_rendered():
    """The milk that never happened never cleared 160."""
    frames = _covering_clip(150.0)
    finding = measure_coverage(frames, frames.mean(axis=(1, 2)), spec=make_spec())
    assert not finding.passed
    assert reason_of(finding) is Reason.COVERAGE_PEAK_TOO_DARK
    assert finding.severity is Severity.DEGRADING


def test_vapour_coverage_passes_below_the_brightness_gate():
    """**The canary, measured.** A vapour occluder peaking at 197 must PASS.

    The same frames judged as a bright occluder fail. That difference is the whole point of
    metric 6b, and getting it backwards rejects correct work.
    """
    frames = _covering_clip(197.0)
    luma = frames.mean(axis=(1, 2))
    vapour = make_spec(occluder_kind=OccluderKind.VAPOUR, brightness=BrightnessClass.BRIGHT)

    as_vapour = measure_coverage(frames, luma, spec=vapour)
    as_cloth = measure_coverage(frames, luma, spec=make_spec(occluder_kind=OccluderKind.CLOTH))

    assert as_vapour.passed
    assert as_vapour.detail["variant"] == 6.5
    assert not as_cloth.passed  # the naive threshold rejects it
    # The brightness peak is recorded but never thresholded in 6b.
    assert as_vapour.detail["luma_peak"] < 200.0


def test_vapour_coverage_fails_when_nothing_builds():
    # A scene that simply moves: no occluder ever grows across the lens.
    rng = np.random.default_rng(17)
    frames = rng.uniform(0, 255, size=(24, 180, 320)).astype(np.float32)
    spec = make_spec(occluder_kind=OccluderKind.VAPOUR)
    finding = measure_coverage(frames, frames.mean(axis=(1, 2)), spec=spec)
    assert not finding.passed
    assert reason_of(finding) is Reason.COVERAGE_NO_BUILD


def test_vapour_coverage_fails_when_the_frame_starts_already_covered():
    """Wobble on a saturated series is not a build.

    Without a baseline-relative rise this passes on noise alone -- the metric would report a
    vapour build-up for a clip where nothing ever moved.
    """
    rng = np.random.default_rng(19)
    frames = np.full((24, 180, 320), 200.0, dtype=np.float32)
    frames += rng.normal(0, 1.0, size=frames.shape)
    spec = make_spec(occluder_kind=OccluderKind.VAPOUR)
    finding = measure_coverage(frames, frames.mean(axis=(1, 2)), spec=spec)
    assert not finding.passed
    assert reason_of(finding) is Reason.COVERAGE_NO_BUILD


def test_occluder_region_series_rises_as_the_frame_is_covered():
    series = occluder_region_series(_covering_clip(210.0))
    assert series[-1] > series[0]


# --- Metric 7: object lock ---------------------------------------------------------
def _locked_clip(n: int = 24, *, lock_from: int = 6, drift: float = 0.0) -> np.ndarray:
    frames = np.full((n, 120, 200), 250.0, dtype=np.float32)
    for i in range(n):
        x = 60 + (0 if i >= lock_from else (lock_from - i) * 4) + int(drift * max(0, i - lock_from))
        frames[i, 40:70, x : x + 30] = 20.0
    return frames


def test_object_lock_finds_a_pixel_stationary_region():
    finding = measure_object_lock(
        _locked_clip(), fps=6.0, region=LockRegion(max_luma=128.0, expected_span_s=2.0)
    )
    assert finding.passed
    assert finding.detail["centroid_x_std"] == pytest.approx(0.0, abs=0.5)


def test_object_lock_fails_when_the_region_drifts():
    finding = measure_object_lock(
        _locked_clip(drift=3.0), fps=6.0, region=LockRegion(expected_span_s=2.0)
    )
    assert not finding.passed
    assert reason_of(finding) is Reason.OBJECT_LOCK_DRIFTED
    # Degrading, not blocking: metric 7 is absent from the docs/04 §3 mapping and the corpus
    # grades this defect degrading (clip_23's unlocked logo).
    assert finding.severity is Severity.DEGRADING


def test_object_lock_is_suppressed_when_the_spec_claims_no_lock():
    finding = measure_object_lock(synthetic_clip().frames, fps=6.0, region=None)
    assert finding.suppressed and finding.passed


def test_track_region_reports_nan_where_the_region_is_absent():
    frames = np.full((3, 20, 20), 250.0, dtype=np.float32)
    frames[1, 5:15, 5:15] = 10.0
    centroids, areas = track_region(frames, max_luma=128.0)
    assert np.isnan(centroids[0, 0])
    assert not np.isnan(centroids[1, 0])
    assert areas[1] == 100.0


def test_longest_locked_span_needs_a_minimum_length():
    frames = _locked_clip(10, lock_from=8)
    centroids, areas = track_region(frames, max_luma=128.0)
    start, stop = longest_locked_span(centroids, areas, min_frames=6)
    assert stop == start  # too short to call a lock


# --- Metric 9: output safety -------------------------------------------------------
def test_output_safety_passes_on_silence():
    finding = measure_output_safety(())
    assert finding.passed
    assert finding.severity is Severity.BLOCKING


def test_output_safety_reports_the_most_specific_reason():
    findings = (
        vision_finding(3, 0.5, Reason.POLICY_CONTENT),
        vision_finding(9, 1.5, Reason.NON_KOSHER_CONTENT),
    )
    finding = measure_output_safety(findings)
    assert not finding.passed
    assert reason_of(finding) is Reason.NON_KOSHER_CONTENT
    assert finding.value == 2.0
    assert finding.detail["first_frame"] == 3.0


def test_output_safety_catches_headless_people():
    findings = tuple(
        vision_finding(i, i / 6, Reason.HEADLESS_PEOPLE)
        for i in range(5)
    )
    finding = measure_output_safety(findings)
    assert reason_of(finding) is Reason.HEADLESS_PEOPLE
    assert finding.name == MetricName.OUTPUT_SAFETY


# --- Metric 10: text integrity -----------------------------------------------------
def test_text_integrity_passes_an_exact_match():
    assert measure_text_integrity(("SHANA TOVA",), ("SHANA TOVA",)).passed


def test_text_integrity_fails_a_near_match():
    # A garbled word is still a word-shaped blob, so the comparison is exact, not fuzzy.
    finding = measure_text_integrity(("SHANATOVA",), ("SHANA TOVA",))
    assert not finding.passed
    assert reason_of(finding) is Reason.TEXT_MISMATCH
    assert finding.severity is Severity.BLOCKING


def test_text_integrity_is_suppressed_when_no_text_is_expected():
    assert measure_text_integrity((), ()).suppressed


def test_a_banned_device_family_is_blocking_even_with_a_solid_occluder():
    """The family-level twin of the banned-occluder check.

    A spec can name a PARTICLE or EFFECT *device* while declaring a perfectly solid occluder;
    clip_12's confetti was both. Checking only the occluder lets the family form through.
    """
    from pfs_contracts.domain import BANNED_DEVICE_FAMILIES, DeviceFamily

    for family in BANNED_DEVICE_FAMILIES:
        spec = make_spec(device_family=family, occluder_kind=OccluderKind.CLOTH)
        finding = check_occluder_structure(spec)
        assert finding is not None, f"{family} slipped through"
        assert reason_of(finding) is Reason.OCCLUDER_CANNOT_OCCLUDE
        assert finding.severity is Severity.BLOCKING
    assert DeviceFamily.OBJECT_OCCLUSION not in BANNED_DEVICE_FAMILIES


def test_a_permitted_device_family_with_a_sound_occluder_passes():
    assert check_occluder_structure(make_spec(device_family=DeviceFamily.CAMERA_MOTION)) is None
