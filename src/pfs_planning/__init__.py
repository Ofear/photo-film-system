"""PFS section S4: Story & Planning. See docs/08 §3.

Route order, segment boundaries, the beat grid, duration quantization, transition-device
selection from the device library, and variety enforcement on device family.

The boundary this section is judged on: it emits **structure**, never prose.
`occluder.kind = CLOTH`, not "a white coat sweeps across the lens". Every string that leaves
here is either an enum value or a verbatim copy of analysis output; S5 owns every word a video
model ever reads.
"""

from .actions import (
    GROUP_WHO,
    ActionVerb,
    PhaseKind,
    build_people_actions,
    build_phases,
    distinct_people,
    partition_descriptors,
)
from .beats import (
    DEFAULT_SECONDS_PER_CLIP,
    DurationPlan,
    analyze_track,
    beat_seconds,
    plan_durations,
    quantize_duration,
    section_boundary_clips,
    snap_to_beat,
)
from .devices import (
    DEVICE_LIBRARY,
    DEVICES_BY_ID,
    HARD_CUT_FAMILY,
    INTERIOR_SETTINGS,
    REQUIREMENT_KEYWORDS,
    Device,
    RiskLevel,
    SourceRequirement,
    banned_devices,
    devices_in_family,
    eligible_devices,
    is_emittable,
    satisfied_requirements,
    source_object_for,
)
from .planner import (
    FilmPlan,
    FilmPlanner,
    JoinChoice,
    PlannedClip,
    PlanningError,
    PlanningInfeasible,
    PlanRequest,
    unchained_boundaries,
    validate_plan,
)
from .route import (
    chain_by_people,
    group_by_setting,
    identity_changes,
    is_identity_change,
    order_photos,
    pick_connective_object,
    setting_changes,
)
from .script import (
    NOT_BEAT_DRIVEN,
    SceneBrief,
    ScriptError,
    plan_scripted_film,
)
from .segments import (
    MAX_CLIPS_PER_SEGMENT,
    BoundaryKind,
    Segment,
    longest_segment,
    place_boundaries,
    segment_of_clip,
)
from .variety import VarietyTracker, family_shares

__all__ = [
    "DEFAULT_SECONDS_PER_CLIP",
    "DEVICES_BY_ID",
    "DEVICE_LIBRARY",
    "GROUP_WHO",
    "HARD_CUT_FAMILY",
    "INTERIOR_SETTINGS",
    "MAX_CLIPS_PER_SEGMENT",
    "NOT_BEAT_DRIVEN",
    "REQUIREMENT_KEYWORDS",
    "ActionVerb",
    "BoundaryKind",
    "Device",
    "DurationPlan",
    "FilmPlan",
    "FilmPlanner",
    "JoinChoice",
    "PhaseKind",
    "PlanRequest",
    "PlannedClip",
    "PlanningError",
    "PlanningInfeasible",
    "RiskLevel",
    "SceneBrief",
    "ScriptError",
    "Segment",
    "SourceRequirement",
    "VarietyTracker",
    "analyze_track",
    "banned_devices",
    "beat_seconds",
    "build_people_actions",
    "build_phases",
    "chain_by_people",
    "devices_in_family",
    "distinct_people",
    "eligible_devices",
    "family_shares",
    "group_by_setting",
    "identity_changes",
    "is_emittable",
    "is_identity_change",
    "longest_segment",
    "order_photos",
    "partition_descriptors",
    "pick_connective_object",
    "place_boundaries",
    "plan_durations",
    "plan_scripted_film",
    "quantize_duration",
    "satisfied_requirements",
    "section_boundary_clips",
    "segment_of_clip",
    "setting_changes",
    "snap_to_beat",
    "source_object_for",
    "unchained_boundaries",
    "validate_plan",
]
