"""The repair ladder (`docs/04 §4`).

**A retry must mutate the prompt, not re-roll it.** Re-rolling a non-deterministic model
sometimes works, but every fix in the reference project was editorial.

**This module requests repairs by rule and never writes the words.** Every rung emits a rule
id, a structural patch for the `TransitionSpec`, and structured directives. S5 renders the
prose (`docs/08 §7` item 2). If a sentence destined for a video model ever appears in this
file, the boundary has leaked -- so directives carry flags and enum values, never text.

Every repair is recorded as a new spec version with `created_by = 'repair:<rule>'`
(`RepairRequest.created_by`), which is what makes the ladder measurable and eventually
learnable.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pfs_contracts.domain import (
    BrightnessClass,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    OccluderKind,
    QCMetric,
    TransitionSpec,
)

from .thresholds import MAX_REPAIRS_PER_CLIP, MAX_SPEND_MULTIPLIER
from .types import Reason, RepairRequest, reason_of

#: A clip may never be shortened below this. Under it there is no room for an action to
#: land, and the freeze the shortening was meant to fix comes back.
MIN_DURATION_S = 4

Rung = Callable[[TransitionSpec, QCMetric], RepairRequest | None]


def _shorten(spec: TransitionSpec) -> dict[str, object]:
    return {"duration_s": max(MIN_DURATION_S, spec.duration_s - 1)}


def _occluder_patch(spec: TransitionSpec, **fields: object) -> dict[str, object]:
    """A patch naming only the occluder fields this repair changes.

    Two deliberate omissions:

    * `source_object` is never emitted. It is a *description* ("white visitor coat"), and
      descriptions belong to S4/S5. Relaying one here would put wording in QC's output, and
      carrying the old one forward across a kind change would be wrong anyway -- confetti's
      source object is not cloth's. A kind change therefore asks for it to be re-selected.
    * fields the repair does not touch are left out, so the consumer merges rather than
      having QC restate a spec it does not own.
    """
    patch = dict(fields)
    if spec.occluder is None:
        patch.setdefault("kind", OccluderKind.SOLID_OBJECT.value)
        patch.setdefault("entry", EntryMode.FROM_FRAME_EDGE.value)
        patch.setdefault("brightness_class", BrightnessClass.NEUTRAL.value)
        patch.setdefault("coverage", CoverageMode.FULL_FRAME.value)
    return {"occluder": patch}


def _changes_kind(spec: TransitionSpec, kind: OccluderKind) -> dict[str, object]:
    """Directives for a repair that replaces the occluder with a different kind."""
    if spec.occluder is not None and spec.occluder.kind is kind:
        return {}
    return {"reselect_source_object": True}


# --- Join and brightness (metrics 1, 2) --------------------------------------------
# Chaining from the previous clip's real last frame is what turns a 12-point join into a
# 2.6-3.7 one, so the first rung re-derives the chain frame rather than touching the prose.


def _join_reextract(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="join.reextract_chain_frame",
        reason=reason_of(finding),
        rung=1,
        directives={"chain_from": "previous_last_frame", "regenerate": True},
    )


def _join_describe_from_chain(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    # The opening must be described from the ACTUAL chain frame, never from the source
    # photo: 19b landed a man holding a wooden plaque that was never in the original.
    return RepairRequest(
        rule="join.describe_opening_from_chain_frame",
        reason=reason_of(finding),
        rung=2,
        directives={"opening_source": "resolved_frame"},
    )


def _join_reduce_duration(spec: TransitionSpec, finding: QCMetric) -> RepairRequest | None:
    if spec.duration_s <= MIN_DURATION_S:
        return None
    return RepairRequest(
        rule="join.reduce_duration",
        reason=reason_of(finding),
        rung=3,
        spec_patch=_shorten(spec),
    )


# --- Freeze (metrics 3, 4) ----------------------------------------------------------
# The freeze is idle time. Shorten the clip, then fill it with named action.


def _freeze_reduce_duration(spec: TransitionSpec, finding: QCMetric) -> RepairRequest | None:
    if spec.duration_s <= MIN_DURATION_S:
        return None
    return RepairRequest(
        rule="freeze.reduce_duration",
        reason=reason_of(finding),
        rung=1,
        spec_patch=_shorten(spec),
    )


def _freeze_action_per_person(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    # A named action for every visible person, one group clause so nobody is left without
    # something to hold, and an explicit no-hold clause. S5 writes all of it.
    return RepairRequest(
        rule="freeze.action_per_person",
        reason=reason_of(finding),
        rung=2,
        spec_patch={"constraints": {"no_freeze": True}},
        directives={
            "action_per_visible_person": True,
            "require_group_clause": True,
            "require_no_hold_clause": True,
        },
    )


def _freeze_split(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="freeze.split_into_two_clips",
        reason=reason_of(finding),
        rung=3,
        directives={"split_count": 2},
    )


# --- Dissolve (metric 5) ------------------------------------------------------------
# A scene change needs solid opaque matter in motion. Each rung moves further from the
# blend: solid occluder, then a structurally immune family, then no cut at all.


def _dissolve_swap_to_solid(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="dissolve.swap_to_solid_occluder",
        reason=reason_of(finding),
        rung=1,
        spec_patch=_occluder_patch(
            spec,
            kind=OccluderKind.CLOTH.value,
            coverage=CoverageMode.FULL_FRAME.value,
            entry=EntryMode.FROM_FRAME_EDGE.value,
        ),
        directives={"require_full_occlusion": True} | _changes_kind(spec, OccluderKind.CLOTH),
    )


def _dissolve_switch_family(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    # Prefer MOTION_BLUR: structurally immune, because there is no moment where two scenes
    # can be co-present.
    return RepairRequest(
        rule="dissolve.switch_device_family",
        reason=reason_of(finding),
        rung=2,
        spec_patch={"device_family": DeviceFamily.CAMERA_MOTION.value}
        | _occluder_patch(spec, kind=OccluderKind.MOTION_BLUR.value),
        directives={"preferred_kind": OccluderKind.MOTION_BLUR.value}
        | _changes_kind(spec, OccluderKind.MOTION_BLUR),
    )


def _dissolve_walkthrough(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="dissolve.convert_to_walkthrough",
        reason=reason_of(finding),
        rung=3,
        spec_patch={"device_family": DeviceFamily.CONTINUOUS_TRAVEL.value}
        | _occluder_patch(spec, kind=OccluderKind.ARCHITECTURAL_EDGE.value),
        directives=_changes_kind(spec, OccluderKind.ARCHITECTURAL_EDGE),
    )


# --- Coverage (metric 6) ------------------------------------------------------------


def _coverage_force_frame_edge(spec: TransitionSpec, finding: QCMetric) -> RepairRequest | None:
    """The clip_19 fix: a prop asserted as already present in an immutable first frame is
    not there, so the model substitutes whatever really is -- twice, in that case. Forcing a
    frame-edge entry gives the prop a way into the shot."""
    if spec.occluder is None or spec.occluder.entry is EntryMode.FROM_FRAME_EDGE:
        return None
    return RepairRequest(
        rule="coverage.force_frame_edge_entry",
        reason=reason_of(finding),
        rung=1,
        spec_patch=_occluder_patch(spec, entry=EntryMode.FROM_FRAME_EDGE.value),
    )


def _coverage_densify(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="coverage.densify_occluder",
        reason=reason_of(finding),
        rung=2,
        spec_patch=_occluder_patch(spec, coverage=CoverageMode.FULL_FRAME.value),
        directives={"require_full_occlusion": True, "increase_occluder_scale": True},
    )


def _coverage_travel_into(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="coverage.change_entry_to_camera_travels_into",
        reason=reason_of(finding),
        rung=3,
        spec_patch=_occluder_patch(spec, entry=EntryMode.CAMERA_TRAVELS_INTO.value),
    )


# --- Object lock (metric 7) ---------------------------------------------------------


def _lock_assert(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="object_lock.assert_lock",
        reason=reason_of(finding),
        rung=1,
        spec_patch={"constraints": {"no_autonomous_object_motion": True}},
        directives={"require_lock_clause": True, "negation_count": 4},
    )


def _lock_reduce_move(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="object_lock.reduce_camera_move_before_lock",
        reason=reason_of(finding),
        rung=2,
        directives={"reduce_amplitude": True},
    )


# --- Dead hold (metric 11) ----------------------------------------------------------


def _deadhold_brighten(spec: TransitionSpec, finding: QCMetric) -> RepairRequest | None:
    if spec.occluder is None or spec.occluder.brightness_class is not BrightnessClass.DARK:
        return None
    return RepairRequest(
        rule="dead_hold.switch_brightness_class_to_bright",
        reason=reason_of(finding),
        rung=1,
        spec_patch=_occluder_patch(spec, brightness_class=BrightnessClass.BRIGHT.value),
    )


def _deadhold_change_family(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="dead_hold.change_device_family",
        reason=reason_of(finding),
        rung=2,
        spec_patch={"device_family": DeviceFamily.CAMERA_MOTION.value},
    )


# --- Safety (metric 9) --------------------------------------------------------------
# Escalate, never auto-accept.


def _safety_negative_constraints(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="safety.add_negative_constraints",
        reason=reason_of(finding),
        rung=1,
        directives={
            "targeted_negatives": True,
            # For food: forbid rendering the contents at all rather than describing them.
            "forbid_object_contents": reason_of(finding) is Reason.NON_KOSHER_CONTENT,
        },
    )


def _safety_remove_object(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="safety.remove_offending_object",
        reason=reason_of(finding),
        rung=2,
        directives={"drop_offending_object": True},
    )


def _safety_drop_pair(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="safety.drop_photo_pair",
        reason=reason_of(finding),
        rung=3,
        directives={"drop_photo_pair": True},
    )


# --- Text (metric 10) ---------------------------------------------------------------


def _text_force_resolution(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="text.force_max_resolution",
        reason=reason_of(finding),
        rung=1,
        directives={"resolution": "max", "latin_case": "upper"},
    )


def _text_defer_to_overlay(spec: TransitionSpec, finding: QCMetric) -> RepairRequest:
    return RepairRequest(
        rule="text.defer_to_assembly_overlay",
        reason=reason_of(finding),
        rung=2,
        spec_patch={"constraints": {"no_text": True}},
        directives={"render_text_in_assembly": True},
    )


# One tuple per *cause*, shared by every reason that is that cause measured differently.
# Sharing the object is load-bearing: `plan_repairs` uses it to avoid spending two of the
# user's three attempts on one problem.
_JOIN_RUNGS: tuple[Rung, ...] = (
    _join_reextract,
    _join_describe_from_chain,
    _join_reduce_duration,
)
_FREEZE_RUNGS: tuple[Rung, ...] = (
    _freeze_reduce_duration,
    _freeze_action_per_person,
    _freeze_split,
)
_DISSOLVE_RUNGS: tuple[Rung, ...] = (
    _dissolve_swap_to_solid,
    _dissolve_switch_family,
    _dissolve_walkthrough,
)
_COVERAGE_RUNGS: tuple[Rung, ...] = (
    _coverage_force_frame_edge,
    _coverage_densify,
    _coverage_travel_into,
)
_LOCK_RUNGS: tuple[Rung, ...] = (_lock_assert, _lock_reduce_move)
_DEAD_HOLD_RUNGS: tuple[Rung, ...] = (_deadhold_brighten, _deadhold_change_family)
_SAFETY_RUNGS: tuple[Rung, ...] = (
    _safety_negative_constraints,
    _safety_remove_object,
    _safety_drop_pair,
)
_TEXT_RUNGS: tuple[Rung, ...] = (_text_force_resolution, _text_defer_to_overlay)

LADDER: dict[Reason, tuple[Rung, ...]] = {
    Reason.JOIN_TOO_HIGH: _JOIN_RUNGS,
    Reason.BRIGHTNESS_DRIFT_TOO_HIGH: _JOIN_RUNGS,
    Reason.FROZEN_SAMPLES: _FREEZE_RUNGS,
    Reason.LOW_MEAN_MOTION: _FREEZE_RUNGS,
    Reason.DISSOLVE_BLEND: _DISSOLVE_RUNGS,
    Reason.OCCLUDER_MISSING: _DISSOLVE_RUNGS,
    Reason.OCCLUDER_CANNOT_OCCLUDE: _DISSOLVE_RUNGS,
    Reason.OCCLUDER_PARTIAL_COVERAGE: _DISSOLVE_RUNGS,
    Reason.COVERAGE_PEAK_TOO_DARK: _COVERAGE_RUNGS,
    Reason.COVERAGE_NO_BUILD: _COVERAGE_RUNGS,
    Reason.OBJECT_LOCK_DRIFTED: _LOCK_RUNGS,
    Reason.DEAD_HOLD_TOO_LONG: _DEAD_HOLD_RUNGS,
    Reason.POLICY_CONTENT: _SAFETY_RUNGS,
    Reason.NON_KOSHER_CONTENT: _SAFETY_RUNGS,
    Reason.HEADLESS_PEOPLE: _SAFETY_RUNGS,
    Reason.DEFORMED_PEOPLE: _SAFETY_RUNGS,
    Reason.FABRICATED_SPEECH: _SAFETY_RUNGS,
    Reason.UNSTATED_PHYSICS: _SAFETY_RUNGS,
    Reason.TEXT_MISMATCH: _TEXT_RUNGS,
}

#: Reasons that must never be auto-accepted even when the ladder runs out (`docs/04 §4`).
NEVER_AUTO_ACCEPT: frozenset[Reason] = frozenset(
    {
        Reason.POLICY_CONTENT,
        Reason.NON_KOSHER_CONTENT,
        Reason.HEADLESS_PEOPLE,
        Reason.DEFORMED_PEOPLE,
        Reason.FABRICATED_SPEECH,
        Reason.UNSTATED_PHYSICS,
    }
)


def plan_repairs(
    findings: Sequence[QCMetric],
    spec: TransitionSpec,
    *,
    attempt: int = 0,
    max_repairs: int = MAX_REPAIRS_PER_CLIP,
) -> tuple[RepairRequest, ...]:
    """Which repairs to request for this attempt.

    `attempt` is how many repairs this clip has already had, which selects the rung. One
    request per failed metric, highest severity first, and nothing at all once the cap is
    reached -- the cap is the user's money.
    """
    if attempt >= max_repairs:
        return ()
    active = [f for f in findings if not f.passed and not f.suppressed]
    # Blocking first: no point shortening a clip that is going to be thrown away.
    order = {"blocking": 0, "degrading": 1, "cosmetic": 2}
    active.sort(key=lambda f: order.get(f.severity.value, 3))

    out: list[RepairRequest] = []
    seen_rules: set[str] = set()
    seen_ladders: set[int] = set()
    for finding in active:
        rungs = LADDER.get(reason_of(finding), ())
        if attempt >= len(rungs):
            continue
        # Metrics that share a ladder share a cause: join and brightness drift are the same
        # defect measured two ways, and requesting two rungs for it would spend two of the
        # user's three attempts on one problem.
        if id(rungs) in seen_ladders:
            continue
        seen_ladders.add(id(rungs))
        for rung in rungs[attempt:]:
            request = rung(spec, finding)
            if request is not None and request.rule not in seen_rules:
                seen_rules.add(request.rule)
                out.append(request)
                break
    return tuple(out)


def spend_cap_multiplier() -> float:
    """Max spend per clip as a multiple of its base cost (`docs/04 §4`)."""
    return MAX_SPEND_MULTIPLIER
