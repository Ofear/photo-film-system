"""The shared image primitives."""

from __future__ import annotations

import numpy as np
import pytest

from pfs_qc.metrics.signals import (
    dominant_region_fraction,
    edge_magnitude,
    longest_true_run,
    mean_abs_diff,
    mid_window,
    modal_luma,
    monotone_build,
    normalized_correlation,
    structural_similarity,
)


def test_edge_magnitude_is_zero_on_a_flat_frame():
    assert edge_magnitude(np.full((10, 10), 42.0)).max() == 0.0


def test_edge_magnitude_finds_an_edge():
    frame = np.zeros((10, 10))
    frame[:, 5:] = 255.0
    assert edge_magnitude(frame).max() > 100.0


def test_normalized_correlation_is_one_for_identical_input():
    rng = np.random.default_rng(0)
    a = rng.normal(size=(8, 8))
    assert normalized_correlation(a, a) == pytest.approx(1.0)


def test_normalized_correlation_is_minus_one_for_inverted_input():
    rng = np.random.default_rng(1)
    a = rng.normal(size=(8, 8))
    assert normalized_correlation(a, -a) == pytest.approx(-1.0)


def test_normalized_correlation_of_a_constant_array_is_zero():
    # A featureless frame correlates with nothing. Returning 0 rather than raising keeps a
    # black transition frame from crashing the dissolve metric.
    assert normalized_correlation(np.ones((4, 4)), np.arange(16.0).reshape(4, 4)) == 0.0


def test_normalized_correlation_rejects_a_shape_mismatch():
    with pytest.raises(ValueError, match="shape mismatch"):
        normalized_correlation(np.zeros((2, 2)), np.zeros((3, 3)))


def test_structural_similarity_is_high_for_the_same_scene_at_a_different_exposure():
    rng = np.random.default_rng(2)
    scene = rng.uniform(0, 200, size=(40, 40))
    # Comparing edges, not pixels, is what makes this robust to exposure.
    assert structural_similarity(scene, np.clip(scene * 0.7 + 30, 0, 255)) > 0.9


def test_mean_abs_diff_matches_a_known_offset():
    a = np.zeros((5, 5))
    b = np.full((5, 5), 3.0)
    assert mean_abs_diff(a, b) == pytest.approx(3.0)


def test_mean_abs_diff_rejects_a_shape_mismatch():
    with pytest.raises(ValueError, match="shape mismatch"):
        mean_abs_diff(np.zeros((2, 2)), np.zeros((2, 3)))


def test_modal_luma_finds_the_dominant_surface():
    frame = np.full((20, 20), 210.0)
    frame[:2] = 10.0
    assert modal_luma(frame) == pytest.approx(212.0, abs=8.0)


def test_dominant_region_fraction_measures_coverage_without_brightness():
    # The same geometry at two very different brightnesses must measure the same coverage.
    bright = np.full((10, 10), 250.0)
    bright[:, :3] = 0.0
    dark = np.full((10, 10), 30.0)
    dark[:, :3] = 200.0
    assert dominant_region_fraction(bright, tolerance=18.0) == pytest.approx(0.7)
    assert dominant_region_fraction(dark, tolerance=18.0) == pytest.approx(0.7)


def test_longest_true_run_finds_the_longest_not_the_first():
    start, length = longest_true_run(np.array([True, False, True, True, True, False]))
    assert (start, length) == (2, 3)


def test_longest_true_run_on_all_false():
    assert longest_true_run(np.zeros(5, dtype=bool)) == (0, 0)


def test_mid_window_trims_both_ends():
    assert mid_window(100, 0.15) == (15, 85)


def test_mid_window_is_never_empty_for_a_short_series():
    lo, hi = mid_window(3, 0.15)
    assert hi > lo


def test_mid_window_of_an_empty_series():
    assert mid_window(0, 0.15) == (0, 0)


def test_monotone_build_scores_a_steady_rise():
    build, peak, rise = monotone_build(np.array([0.1, 0.3, 0.5, 0.9, 0.4]))
    assert build == 1.0
    assert peak == 3
    assert rise == pytest.approx(0.9 - 0.4)  # peak above the median, not above frame 0


def test_monotone_build_reports_no_rise_for_an_already_covered_frame():
    # A series that starts saturated has no room to build, so wobble must not read as a rise.
    _, _, rise = monotone_build(np.array([0.95, 0.93, 0.97, 0.94, 0.96]))
    assert rise < 0.05


def test_monotone_build_penalises_a_series_that_falls_back():
    build, _, _ = monotone_build(np.array([0.1, 0.6, 0.2, 0.7, 0.3, 0.9]))
    assert build < 0.7


def test_monotone_build_reports_no_build_when_the_peak_is_the_first_frame():
    # A series that only decays never built, whatever its amplitude.
    build, peak, _ = monotone_build(np.array([0.9, 0.4, 0.2]))
    assert (build, peak) == (0.0, 0)


def test_monotone_build_of_an_empty_series():
    assert monotone_build(np.array([])) == (0.0, 0, 0.0)
