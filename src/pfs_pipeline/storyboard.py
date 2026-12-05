"""`pfs_planning.FilmPlan` -> `pfs_api.StoryboardRecord`: the Gate B projection.

The API must not plan (`docs/08 §3`) and the planner must not know what a screen looks like, so
the translation between the two lives here — the same reason `compose.translate_plan` does.

One rule shapes every line of it: **a field is filled from its owner or left empty.** The
planner owns the route, the devices, the durations and every static verdict; S5 owns prose; S7
owns the risk columns. Where none of them has an answer yet the field stays at its default and
the gap is named in a CCR, because a plausible value invented here is one the next reader
believes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pfs_api.records import (
    ClipPlanRecord,
    DeviceOptionRecord,
    OccluderView,
    SegmentRecord,
    StoryboardRecord,
    ViolationRecord,
)
from pfs_contracts.domain.spec import ClipContext, TransitionSpec
from pfs_contracts.domain.values import PhotoFacts, Violation
from pfs_models.prose import ProseViolation
from pfs_planning.devices import DEVICE_LIBRARY, HARD_CUT_FAMILY
from pfs_planning.planner import FilmPlan, PlannedClip, validate_plan


def _value(item: Any) -> Any:
    """An enum's value, or the thing itself. The API's records are plain strings by design —
    a client must not have to import S4's enums to read a storyboard."""
    return getattr(item, "value", item)


def device_catalogue(
    warnings: Mapping[str, str] | None = None,
) -> list[DeviceOptionRecord]:
    """`DEVICE_LIBRARY` projected onto the editor's option list, plus the hard cut.

    The three risk columns come through **verbatim**, which is the whole point: they are measured
    from making one film, and `pfs_api.memory._BRIDGED_DEVICE_CATALOGUE` deliberately left them at
    their defaults rather than keep a second copy of a measurement that could disagree. Wiring
    this in is what makes them real.

    `requires` comes through as plain `SourceRequirement` tokens so a client can say *why* a
    device may not fit a pair without importing S4's enum — CCR Ask 2, half of which needs no
    change to S4 at all.

    `warning` is the other half and is **not** authored here. `Device` has no such field, and a
    warning composed by the composition root would be this package holding an opinion about a
    transition; the CCR asks whoever owns the row to author it. Until then the parameter above
    lets a caller supply the text it already has, explicitly, rather than this function shipping
    a copy nobody can keep in sync.

    Nothing is filtered and `banned` does not mean unselectable (`AC-M2-18`): the two banned rows
    carry the loudest warning in the product and are still the user's to pick.
    """
    texts = dict(warnings or {})
    return [
        DeviceOptionRecord(
            device_id=device.device_id,
            family=_value(device.family),
            warning=texts.get(device.device_id, ""),
            occluder_kind=_value(device.occluder_kind) or "",
            identity_safe=device.identity_safe,
            banned=device.banned,
            dissolve_risk=_value(device.dissolve_risk),
            dead_hold_risk=_value(device.dead_hold_risk),
            freeze_risk=_value(device.freeze_risk),
            requires=[_value(r) for r in device.requires],
        )
        for device in DEVICE_LIBRARY
    ]


def violation_record(violation: Violation, *, clip_id: str = "") -> ViolationRecord:
    """`clip_id` is carried, never parsed back out of the message: substring-matching an id out
    of "clip_15 repeats a family within 3 clips of clip_14" takes the id mentioned *first* and
    attributes the finding to the wrong Gate B row."""
    return ViolationRecord(
        rule_id=violation.rule_id,
        severity=_value(violation.severity),
        message=violation.message,
        suggested_repair=violation.suggested_repair,
        overridden=violation.overridden,
        clip_id=clip_id,
    )


def _occluder_view(spec: TransitionSpec) -> OccluderView | None:
    occluder = spec.occluder
    if occluder is None:
        return None
    return OccluderView(
        kind=_value(occluder.kind),
        source_object=occluder.source_object,
        entry=_value(occluder.entry),
        brightness_class=_value(occluder.brightness_class),
    )


def assign_clip_ids(
    plan: FilmPlan, previous: Sequence[ClipPlanRecord] = ()
) -> list[str]:
    """One id per planned clip, reusing an existing row's id for a join that survived.

    A pair that survives a reorder keeps its `clip_id` because that id is how a running job, a
    ledger row and a rendition all refer to the clip; renumbering by position would silently move
    a spend record onto a different join. Ids are never reused twice — two rows carrying one id
    would give the quote two rows for one clip and a segment a duplicate member — and a join with
    no surviving row takes a spare in ordinal order, then a freshly minted `clip-NN`.
    """
    by_pair = {(c.from_photo, c.to_photo): c for c in previous}
    taken: set[str] = set()
    slots: list[str | None] = []
    for clip in plan.clips:
        row = by_pair.get((clip.spec.from_photo, clip.spec.to_photo))
        if row is not None and row.clip_id not in taken:
            taken.add(row.clip_id)
            slots.append(row.clip_id)
        else:
            slots.append(None)

    spare = [c.clip_id for c in sorted(previous, key=lambda c: c.ordinal) if c.clip_id not in taken]
    out: list[str] = []
    for index, slot in enumerate(slots):
        if slot is not None:
            out.append(slot)
            continue
        out.append(spare.pop(0) if spare else f"clip-{index + 1:02d}")
    return out


def _prose_for(
    clip: PlannedClip,
    *,
    n_clips: int,
    previous: ClipPlanRecord | None,
    compiler: Any,
    policy: Any,
) -> tuple[str, str, str]:
    """`(beat, compiled_prompt, refusal)` for one clip. Carried, re-compiled, or empty — never
    invented.

    Four cases, and the middle two are what the re-plan port was filed for:

    * The join and its device are unchanged, so the words still describe what is on screen and
      are carried across.
    * The device changed. A beat line describing the coat that is no longer there would be a lie
      on the screen, so the old prose is dropped and S5's real compiler is asked for new prose.
      That is the whole difference from the local bridge, which could only clear the field.
    * The clip chains. Its opening must be written from the previous clip's real ending, which
      does not exist until that clip has been generated — the reason V10/V11 are deferred at all.
      So `compiled_prompt` is empty for every clip but a segment head until generation runs, and
      that is correct rather than missing. Tested for up front rather than caught after the fact,
      because `ProseViolation` is a `ValueError` and this port's `ValueError` means "the edit is
      refused".
    * **S5 refuses to write the prose at all**, which today means the user picked
      `confetti_particles` or `light_bloom`: `prose.occluder_sentences` raises for PARTICLE and
      LIGHT. The edit is still honoured — the owner's 2026-08-20 decision is that every device is
      selectable, warnings and all (`AC-M2-18`) — so the refusal is returned as the third element
      rather than raised, and the caller records it.
      `docs/ccr/s5-refuses-the-two-devices-the-product-now-allows.md`.

    `beat` is empty in every case where prose was re-compiled, because **nothing in the system
    authors a beat line**: it is a one-line human summary and no section produces one. Filed as
    `docs/ccr/nobody-authors-the-storyboard-beat-line.md`.
    """
    unchanged = (
        previous is not None
        and (previous.from_photo, previous.to_photo) == (clip.spec.from_photo, clip.spec.to_photo)
        and previous.device_id == clip.device_id
    )
    if unchanged and previous is not None:
        return previous.beat, previous.compiled_prompt, ""
    if compiler is None:
        return "", "", ""
    if clip.chains_from_previous:
        return "", "", ""
    try:
        payload = compiler.compile(
            clip.spec,
            ClipContext(
                # 1-BASED: `ClipContext.position_in_film` documents no base, and S5's suite fixes
                # the convention at 1-based. Passing the 0-based ordinal lets a chained clip
                # compile with no resolved opening — a false PASS on the rule that exists to stop
                # 19b's fabricated plaque.
                position_in_film=(clip.ordinal + 1, n_clips),
                chains_from_previous=clip.chains_from_previous,
                policy=policy,
            ),
        )
    except ProseViolation as exc:
        # NOT re-raised, and not swallowed either. Re-raising would reach `edit_storyboard` as a
        # 422 and refuse an edit the product says is the user's to make; swallowing would leave a
        # blank cell with no reason anywhere. So it comes back as a fact about this clip.
        return "", "", str(exc)
    return "", payload.prompt, ""


def storyboard_from_plan(
    plan: FilmPlan,
    *,
    project_id: str,
    tenant_id: str,
    photos: Sequence[PhotoFacts] = (),
    previous: StoryboardRecord | None = None,
    clip_ids: Sequence[str] | None = None,
    devices: Sequence[DeviceOptionRecord] | None = None,
    compiler: Any = None,
    policy: Any = None,
    refusals: dict[str, str] | None = None,
) -> StoryboardRecord:
    """Project a planned film onto the record Gate B renders and the API prices.

    `validation` is the STATIC rules re-run over the finished plan by `validate_plan`, which
    rebuilds the film context from the plan itself rather than trusting the planner's own
    bookkeeping — so a variety bug cannot hide behind the counter that produced it. It needs the
    `PhotoFacts` the plan was built from; without them the list falls back to the advisories the
    planner already attached, which is strictly less and is why the port carries the photos.

    V10/V11 are absent by design, not by omission: they need the resolved first frame, which for
    every clip after the first does not exist until the previous clip has been generated.

    `refusals` is filled in with `clip_id -> reason` for any clip S5 declined to write prose for,
    which is not the same as a clip whose prose is merely deferred. Pass a dict when the caller
    has somewhere to put it; the storyboard is returned either way, because the edit is the
    user's.
    """
    ids = list(clip_ids) if clip_ids is not None else assign_clip_ids(
        plan, previous.clips if previous else ()
    )
    if len(ids) != len(plan.clips):
        raise ValueError(
            f"got {len(ids)} clip id(s) for {len(plan.clips)} planned clip(s); one film cannot "
            "have two clip counts"
        )
    prior = {c.clip_id: c for c in (previous.clips if previous else ())}
    n_clips = len(plan.clips)

    clips: list[ClipPlanRecord] = []
    for clip_id, clip in zip(ids, plan.clips, strict=True):
        beat, prompt, refused = _prose_for(
            clip,
            n_clips=n_clips,
            previous=prior.get(clip_id),
            compiler=compiler,
            policy=policy,
        )
        if refused and refusals is not None:
            refusals[clip_id] = refused
        clips.append(
            ClipPlanRecord(
                clip_id=clip_id,
                ordinal=clip.ordinal,
                duration_s=clip.spec.duration_s,
                resolution=clip.resolution_hint,
                from_photo=clip.spec.from_photo,
                to_photo=clip.spec.to_photo,
                role=_value(clip.spec.role),
                device_family=_value(clip.spec.device_family) or HARD_CUT_FAMILY.value,
                beat=beat,
                compiled_prompt=prompt,
                occluder=_occluder_view(clip.spec),
                device_id=clip.device_id,
                chosen_by_user=clip.chosen_by_user,
                advisories=[violation_record(v, clip_id=clip_id) for v in clip.advisories],
            )
        )

    if photos:
        found = validate_plan(plan, photos)
        validation = [
            violation_record(v, clip_id=ids[ordinal])
            for ordinal, violations in sorted(found.items())
            for v in violations
        ]
    else:
        validation = [v for clip in clips for v in clip.advisories]

    return StoryboardRecord(
        project_id=project_id,
        tenant_id=tenant_id,
        clips=clips,
        segments=[
            SegmentRecord(
                ordinal=segment.ordinal,
                clip_ids=[ids[o] for o in segment.clip_ordinals],
            )
            for segment in plan.segments
        ],
        validation=validation,
        # Carried, never recomputed: the retry factor is an observed multiplier over past QC
        # outcomes, and a reorder does not observe anything.
        retry_factor=previous.retry_factor if previous else None,
        devices=list(devices) if devices is not None else device_catalogue(),
    )


__all__ = [
    "assign_clip_ids",
    "device_catalogue",
    "storyboard_from_plan",
    "violation_record",
]
