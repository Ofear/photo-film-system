"""The 11 metrics of `docs/04 §2`, as pure functions over decoded frames."""

from .coverage import is_exempt, measure_coverage, occluder_region_series, uses_build_variant
from .dissolve import check_occluder_structure, copresence_series, measure_dissolve
from .join import measure_brightness_drift, measure_join
from .landing import measure_landing
from .motion import (
    dead_frame_mask,
    featureless_frame_mask,
    measure_dead_hold,
    measure_freeze,
    measure_mean_motion,
)
from .objectlock import longest_locked_span, measure_object_lock, track_region
from .signals import (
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
from .vision import (
    measure_output_safety,
    measure_text_integrity,
    scan_payload_for_fabricated_speech,
)

__all__ = [
    "check_occluder_structure",
    "copresence_series",
    "dead_frame_mask",
    "dominant_region_fraction",
    "edge_magnitude",
    "featureless_frame_mask",
    "is_exempt",
    "longest_locked_span",
    "longest_true_run",
    "mean_abs_diff",
    "measure_brightness_drift",
    "measure_coverage",
    "measure_dead_hold",
    "measure_dissolve",
    "measure_freeze",
    "measure_join",
    "measure_landing",
    "measure_mean_motion",
    "measure_object_lock",
    "measure_output_safety",
    "measure_text_integrity",
    "mid_window",
    "modal_luma",
    "monotone_build",
    "normalized_correlation",
    "occluder_region_series",
    "scan_payload_for_fabricated_speech",
    "structural_similarity",
    "track_region",
    "uses_build_variant",
]
