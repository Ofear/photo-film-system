"""In-memory implementations of every non-billing port.

No Postgres is available in this build. These are the implementations the whole test suite —
including the parallel-request oversell test — runs against, so they are written to be honest
rather than convenient: tenant filtering on every read, a lock around every mutation, and no
method that a real table could not back.

`migrations/` contains the SQL for the same shapes, unrun.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from itertools import pairwise

from pfs_contracts.domain import DeviceFamily
from pfs_contracts.validation import RULES

from .identity import Tenant, TenantScope, User
from .records import (
    AssetRecord,
    ClipPlanRecord,
    ConsentRecord,
    CurationRecord,
    DeviceOptionRecord,
    EscalationRecord,
    EscalationResolution,
    GateApproval,
    JobRecord,
    JobStatus,
    JoinChoiceRecord,
    LaunchRequest,
    ProjectRecord,
    RenditionRecord,
    SegmentRecord,
    StoryboardEdit,
    StoryboardRecord,
    ViolationRecord,
)


class _Locked:
    def __init__(self) -> None:
        self._lock = threading.RLock()


class InMemoryTenantRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, Tenant] = {}

    def put(self, tenant: Tenant) -> Tenant:
        with self._lock:
            self._items[tenant.id] = tenant
            return tenant

    def get(self, tenant_id: str) -> Tenant | None:
        return self._items.get(tenant_id)


class InMemoryUserRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, User] = {}

    def put(self, user: User) -> User:
        with self._lock:
            self._items[user.id] = user
            return user

    def get(self, scope: TenantScope, user_id: str) -> User | None:
        found = self._items.get(user_id)
        if found is None or found.tenant_id != scope.tenant_id:
            return None
        return found


class InMemoryProjectRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, ProjectRecord] = {}

    def put(self, project: ProjectRecord) -> ProjectRecord:
        with self._lock:
            self._items[project.id] = project
            return project

    def get(self, scope: TenantScope, project_id: str) -> ProjectRecord | None:
        found = self._items.get(project_id)
        if found is None or found.tenant_id != scope.tenant_id:
            return None
        return found

    def list(self, scope: TenantScope) -> list[ProjectRecord]:
        return sorted(
            (p for p in self._items.values() if p.tenant_id == scope.tenant_id),
            key=lambda p: p.id,
        )


class InMemoryConsentRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: list[ConsentRecord] = []

    def put(self, record: ConsentRecord) -> ConsentRecord:
        with self._lock:
            self._items.append(record)
            return record

    def for_project(self, scope: TenantScope, project_id: str) -> list[ConsentRecord]:
        return [
            r
            for r in self._items
            if r.tenant_id == scope.tenant_id and r.project_id == project_id
        ]


class InMemoryAssetRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, AssetRecord] = {}

    def put(self, asset: AssetRecord) -> AssetRecord:
        with self._lock:
            self._items[asset.id] = asset
            return asset

    def get(self, scope: TenantScope, asset_id: str) -> AssetRecord | None:
        found = self._items.get(asset_id)
        if found is None or found.tenant_id != scope.tenant_id:
            return None
        return found

    def for_project(self, scope: TenantScope, project_id: str) -> list[AssetRecord]:
        return sorted(
            (
                a
                for a in self._items.values()
                if a.tenant_id == scope.tenant_id and a.project_id == project_id and not a.deleted
            ),
            key=lambda a: a.id,
        )


class InMemoryCurationRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[tuple[str, str], CurationRecord] = {}

    def put(self, record: CurationRecord) -> CurationRecord:
        with self._lock:
            self._items[(record.tenant_id, record.project_id)] = record
            return record

    def get(self, scope: TenantScope, project_id: str) -> CurationRecord | None:
        return self._items.get((scope.tenant_id, project_id))


class InMemoryStoryboardRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[tuple[str, str], StoryboardRecord] = {}

    def put(self, record: StoryboardRecord) -> StoryboardRecord:
        with self._lock:
            self._items[(record.tenant_id, record.project_id)] = record
            return record

    def get(self, scope: TenantScope, project_id: str) -> StoryboardRecord | None:
        return self._items.get((scope.tenant_id, project_id))


class InMemoryGateRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: list[GateApproval] = []

    def put(self, approval: GateApproval) -> GateApproval:
        with self._lock:
            self._items.append(approval)
            return approval

    def latest(self, scope: TenantScope, project_id: str, gate: str) -> GateApproval | None:
        matches = [
            a
            for a in self._items
            if a.tenant_id == scope.tenant_id and a.project_id == project_id and a.gate == gate
        ]
        return matches[-1] if matches else None

    def history(self, scope: TenantScope, project_id: str) -> list[GateApproval]:
        return [
            a
            for a in self._items
            if a.tenant_id == scope.tenant_id and a.project_id == project_id
        ]


class InMemoryJobRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, JobRecord] = {}

    def put(self, job: JobRecord) -> JobRecord:
        with self._lock:
            self._items[job.id] = job
            return job

    def get(self, scope: TenantScope, job_id: str) -> JobRecord | None:
        found = self._items.get(job_id)
        if found is None or found.tenant_id != scope.tenant_id:
            return None
        return found

    def for_project(self, scope: TenantScope, project_id: str) -> list[JobRecord]:
        return [
            j
            for j in self._items.values()
            if j.tenant_id == scope.tenant_id and j.project_id == project_id
        ]

    def active(self, scope: TenantScope) -> list[JobRecord]:
        live = {
            JobStatus.CREATED,
            JobStatus.PLANNING,
            JobStatus.GENERATING,
            JobStatus.ASSEMBLING,
            JobStatus.DELIVERING,
            JobStatus.PAUSED,
        }
        return [
            j for j in self._items.values() if j.tenant_id == scope.tenant_id and j.status in live
        ]


class InMemoryEscalationRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: list[EscalationRecord] = []

    def put(self, record: EscalationRecord) -> EscalationRecord:
        with self._lock:
            self._items.append(record)
            return record

    def for_job(self, scope: TenantScope, job_id: str) -> list[EscalationRecord]:
        return [
            e for e in self._items if e.tenant_id == scope.tenant_id and e.job_id == job_id
        ]


class InMemoryEscalationResolutionRepo(_Locked):
    """One resolution per (job, clip). A second decision on the same clip is refused upstream with
    a 409 rather than silently overwritten — the first judgement is the one on the record."""

    def __init__(self) -> None:
        super().__init__()
        self._items: dict[tuple[str, str, str], EscalationResolution] = {}

    def put(self, record: EscalationResolution) -> EscalationResolution:
        with self._lock:
            self._items[(record.tenant_id, record.job_id, record.clip_id)] = record
            return record

    def for_job(self, scope: TenantScope, job_id: str) -> list[EscalationResolution]:
        return sorted(
            (
                r
                for r in self._items.values()
                if r.tenant_id == scope.tenant_id and r.job_id == job_id
            ),
            key=lambda r: r.clip_id,
        )

    def for_clip(
        self, scope: TenantScope, job_id: str, clip_id: str
    ) -> EscalationResolution | None:
        return self._items.get((scope.tenant_id, job_id, clip_id))


class InMemoryRenditionRepo(_Locked):
    def __init__(self) -> None:
        super().__init__()
        self._items: list[RenditionRecord] = []

    def put(self, record: RenditionRecord) -> RenditionRecord:
        with self._lock:
            self._items.append(record)
            return record

    def for_job(self, scope: TenantScope, job_id: str) -> list[RenditionRecord]:
        return [
            r for r in self._items if r.tenant_id == scope.tenant_id and r.job_id == job_id
        ]


class RecordingIngestSink(_Locked):
    """Records what was accepted for ingest. S2 replaces this in Wave 3.

    `forget_asset` exists because `DELETE /assets/{assetId}` is also the per-person opt-out
    (`openapi.yaml`): removal has to propagate, not just hide a thumbnail.
    """

    def __init__(self) -> None:
        super().__init__()
        self.uploads: list[tuple[str, str, list[str]]] = []
        self.drive_folders: list[tuple[str, str, str]] = []
        self.forgotten: list[tuple[str, str, str]] = []

    def accept_upload(
        self, scope: TenantScope, project_id: str, filenames: list[str]
    ) -> list[str]:
        with self._lock:
            self.uploads.append((scope.tenant_id, project_id, list(filenames)))
            return list(filenames)

    def accept_drive_folder(self, scope: TenantScope, project_id: str, folder_id: str) -> str:
        with self._lock:
            self.drive_folders.append((scope.tenant_id, project_id, folder_id))
            return folder_id

    def forget_asset(self, scope: TenantScope, asset_id: str, reason: str) -> None:
        with self._lock:
            self.forgotten.append((scope.tenant_id, asset_id, reason))


#: ------------------------------------------------------------------------- #
#: LOCAL BRIDGE — delete when S4 supplies `StoryboardRecord.devices`.
#: Filed as `docs/ccr/api-storyboard-editing-needs-a-replan-port.md`.
#:
#: A mirror of ten rows of `pfs_planning.devices.DEVICE_LIBRARY`, carrying only what the editor has
#: to render: the id, the family, whether it is identity-safe, and a warning. **The risk columns
#: are deliberately NOT copied** — they are measurements, and a second copy of a measurement is a
#: copy that can disagree with the first (`devices.py`: "a row cannot disagree with it"). They are
#: left at their defaults here and come through verbatim once S4 fills the field in.
#:
#: `confetti_particles` and `light_bloom` are present and `banned=True`, which does **not** mean
#: unselectable (`AC-M2-18`): they carry the loudest warning in the product and are still the
#: user's to pick. Note that `DeviceFamily`'s own docstring still calls PARTICLE and EFFECT "never
#: selectable" — that predates the owner's 2026-08-20 decision and is contracts-owned text, so it
#: is reported in the CCR rather than edited here.
_BRIDGED_DEVICE_CATALOGUE: tuple[DeviceOptionRecord, ...] = (
    DeviceOptionRecord(
        device_id="whip_pan", family="camera_motion", occluder_kind="motion_blur",
        requires=["motivating_gesture"],
        warning="needs a visible person to motivate the look — an eyeline, never a line of speech",
    ),
    DeviceOptionRecord(
        device_id="cloth_billow", family="object_occlusion", occluder_kind="cloth",
        identity_safe=True, requires=["fabric"],
        warning="needs fabric the two photos actually contain",
    ),
    DeviceOptionRecord(
        device_id="liquid_flood_drain", family="object_occlusion", occluder_kind="liquid",
        identity_safe=True, requires=["liquid_source"],
        warning="needs a pourable source in the photos",
    ),
    DeviceOptionRecord(
        device_id="vapour_pass", family="environment", occluder_kind="vapour",
        requires=["vapour_source"],
        warning="judged on progressive build-up, not peak brightness: a cloud interior peaks "
                "around 201 against cloth's 213 and that is correct",
    ),
    DeviceOptionRecord(
        device_id="solid_object_past_lens", family="object_occlusion",
        occluder_kind="solid_object", identity_safe=True, requires=["held_object"],
        warning="highest freeze risk of the occluders",
    ),
    DeviceOptionRecord(
        device_id="architectural_edge", family="architectural",
        occluder_kind="architectural_edge", requires=["architectural_edge"],
        warning="a dark edge trades the dissolve for a dead hold — 0.67s of full black",
    ),
    DeviceOptionRecord(
        device_id="walk_through", family="continuous_travel",
        occluder_kind="architectural_edge", identity_safe=True,
        requires=["two_interior_locations"],
        warning="two OUTDOOR locations cannot be joined by walking through a door",
    ),
    DeviceOptionRecord(
        device_id="scale_warp", family="reality_warp", occluder_kind="solid_object",
        requires=["dense_colourful_object"],
        warning="the only occluding device with any dissolve risk of its own",
    ),
    DeviceOptionRecord(
        device_id="zoom_out_reveal", family="camera_motion", occluder_kind="solid_object",
        requires=["circular_element"],
        warning="needs a circular element to pull out of",
    ),
    DeviceOptionRecord(
        device_id="locked_element_wipe", family="object_occlusion", occluder_kind="solid_object",
        identity_safe=True, requires=["lockable_emblem"],
        warning="needs an emblem or sign present in both photos to lock to",
    ),
    DeviceOptionRecord(
        device_id="confetti_particles", family="particle", occluder_kind="particle", banned=True,
        warning="THIS PRODUCES THE POWERPOINT DISSOLVE. Particles leave gaps, so both scenes "
                "stay visible through the transition — clip 12 was rejected for exactly this. "
                "Selectable, and it is your call.",
    ),
    DeviceOptionRecord(
        device_id="light_bloom", family="effect", occluder_kind="light", banned=True,
        warning="THIS PRODUCES THE POWERPOINT DISSOLVE. Light is not matter and cannot hide a "
                "scene change — clip 16 was rejected for exactly this. Selectable, and it is "
                "your call.",
    ),
)

#: The family a deliberate hard cut counts as, mirroring `pfs_planning.devices.HARD_CUT_FAMILY`.
#: A cut needs a family of its own because V7 counts every clip's family, and borrowing one would
#: eat into another device's 35% share. Bridged for the same reason as the catalogue above.
_HARD_CUT_FAMILY = DeviceFamily.TEMPORAL.value


class LocalReplanner(_Locked):
    """Applies a Gate B edit **without a planner**. S4 replaces this in Wave 3.

    This fake is poorer than reality, never easier — the direction that matters
    (`CLAUDE.md`: "a fake that's easier than reality is a lie nine sections inherit"). It honours
    the user's order and choices exactly, and it is loud about what it cannot do:

    * It cannot re-run `validate_static`, which needs `PhotoFacts` the API does not hold. So the
      only objection it can raise is the one clause that reads the *family alone* — V1's ban on
      PARTICLE/EFFECT (`pfs_contracts.validation.rules._v1`, first branch). Every other rule's
      verdict arrives with the record once S4 is wired.
    * It clears `occluder`, `beat` and `compiled_prompt` on a join the user changed, rather than
      carrying prose written for a different transition. S5 owns every word a model reads, and a
      beat line describing the coat that is no longer there would be a lie on the screen.

    Both limits are in `docs/ccr/api-storyboard-editing-needs-a-replan-port.md`.
    """

    def __init__(self) -> None:
        super().__init__()
        self.edits: list[StoryboardEdit] = []

    def replan(
        self, scope: TenantScope, current: StoryboardRecord, edit: StoryboardEdit
    ) -> StoryboardRecord:
        with self._lock:
            self.edits.append(edit)
        catalogue = list(current.devices) or list(_BRIDGED_DEVICE_CATALOGUE)
        by_id = {d.device_id: d for d in catalogue}
        choices = _index_choices(edit.join_choices, known_devices=set(by_id))

        order = edit.photo_order or _route_photos(current)
        if edit.photo_order:
            _check_order(edit.photo_order, _route_photos(current))
        if len(order) < 2:
            raise ValueError("a film needs at least two photos to make one transition")

        joins = list(pairwise(order))
        rows = _assign_rows(joins, current.clips)
        clips: list[ClipPlanRecord] = []

        for ordinal, (join, source) in enumerate(zip(joins, rows, strict=True)):
            from_photo, to_photo = join
            clip = replace(
                source,
                ordinal=ordinal,
                from_photo=from_photo,
                to_photo=to_photo,
                advisories=list(source.advisories),
            )
            if (source.from_photo, source.to_photo) != join:
                # A join that did not exist before. Nothing S5 wrote applies to it, and neither
                # does any verdict a rule reached about the pair this row used to describe.
                clip = replace(clip, occluder=None, beat="", compiled_prompt="", advisories=[])

            choice = choices.get(join)
            if choice is not None:
                clip = _apply_choice(clip, choice, by_id.get(choice.device_id or ""))
            clips.append(clip)

        return StoryboardRecord(
            project_id=current.project_id,
            tenant_id=current.tenant_id,
            clips=clips,
            segments=_resegment(clips),
            # Film-wide findings are re-derived by the planner, not carried: a V7 share computed
            # over the old route says nothing about the new one.
            validation=[],
            retry_factor=current.retry_factor,
            devices=catalogue,
        )


def _assign_rows(
    joins: list[tuple[str, str]], clips: list[ClipPlanRecord]
) -> list[ClipPlanRecord]:
    """One existing row per new join, each row used exactly once.

    A pair that survives the reorder keeps its own row — that is what keeps a prompt attached to
    the photos it was written about, and a `clip_id` attached to the join a running job knows it
    by. Whatever is left over is dealt out in ordinal order, for its duration and resolution: those
    are what the quote is priced from, and they are the honest part of a row whose pair changed.

    Rows are never reused, because two positions carrying one `clip_id` would give the quote two
    rows for one clip and the segments a duplicate member. The count works out exactly: a reorder
    is a permutation of the same photos, so `len(joins) == len(clips)`.
    """
    if len(joins) != len(clips):
        # Checked in both directions rather than only "enough rows to go round". Too FEW joins is
        # the dangerous side: it would quietly return a shorter film, which is the same silent drop
        # `_check_order` exists to refuse. It is reachable when a route's photos are not distinct,
        # so the guard is not theoretical.
        raise ValueError(
            f"the route has {len(clips)} clip(s) but the order asks for {len(joins)} join(s); an "
            "edit must be a permutation of the same photos, so the clip count cannot change"
        )
    by_pair = {(c.from_photo, c.to_photo): c for c in clips}
    taken: set[str] = set()
    assigned: list[ClipPlanRecord | None] = []
    for join in joins:
        row = by_pair.get(join)
        if row is not None and row.clip_id not in taken:
            taken.add(row.clip_id)
            assigned.append(row)
        else:
            assigned.append(None)

    spare = [c for c in sorted(clips, key=lambda c: c.ordinal) if c.clip_id not in taken]
    out: list[ClipPlanRecord] = []
    for slot in assigned:
        out.append(slot if slot is not None else spare.pop(0))
    return out


def _route_photos(record: StoryboardRecord) -> list[str]:
    """The running order the route implies: the first clip's `from`, then every clip's `to`."""
    clips = sorted(record.clips, key=lambda c: c.ordinal)
    if not clips:
        return []
    return [clips[0].from_photo] + [c.to_photo for c in clips]


def _check_order(order: list[str], known: list[str]) -> None:
    """The user's order, checked loudly. Mirrors `pfs_planning.planner._apply_user_order`.

    Every failure here is silent data loss if it is not raised: an unknown id means the client and
    the server disagree about which photos exist, a duplicate means a photo appears twice, and an
    omission means a photo the user still has selected vanishes from their film without anyone
    saying so. None of those may be repaired by guessing.
    """
    known_set = set(known)
    unknown = [p for p in order if p not in known_set]
    if unknown:
        raise ValueError(f"photo_order names photos that are not in the route: {sorted(unknown)}")
    if len(set(order)) != len(order):
        seen: set[str] = set()
        dupes = sorted({p for p in order if p in seen or bool(seen.add(p))})
        raise ValueError(f"photo_order repeats a photo: {dupes}")
    missing = sorted(known_set - set(order))
    if missing:
        raise ValueError(
            f"photo_order omits {len(missing)} photo(s) of the route: {missing}. Deselect them at "
            "Gate A rather than dropping them from the order, so the drop is recorded as a decision"
        )


def _index_choices(
    choices: list[JoinChoiceRecord], *, known_devices: set[str]
) -> dict[tuple[str, str], JoinChoiceRecord]:
    """By (from_photo, to_photo) — never by ordinal.

    A repeated join is a client bug, not a merge: nothing here may pick a winner.
    """
    out: dict[tuple[str, str], JoinChoiceRecord] = {}
    for choice in choices:
        key = (choice.from_photo, choice.to_photo)
        if key in out:
            raise ValueError(f"two different choices given for the same join {key}")
        if choice.device_id is not None and choice.device_id not in known_devices:
            raise ValueError(
                f"unknown device_id {choice.device_id!r} for join {key}; selectable devices are "
                f"{sorted(known_devices)}"
            )
        out[key] = choice
    return out


def _apply_choice(
    clip: ClipPlanRecord, choice: JoinChoiceRecord, device: DeviceOptionRecord | None
) -> ClipPlanRecord:
    """The user's choice, used verbatim — no eligibility filter and no variety check.

    Those rules exist to protect a *proposal*; this is not one. Every objection they have is still
    computed and reported, which is the split the policy reversal settled: keep every detector,
    change only the verdict.
    """
    hard_cut = choice.device_id is None
    return replace(
        clip,
        device_id=choice.device_id,
        device_family=_HARD_CUT_FAMILY if hard_cut else (device.family if device else ""),
        # Reverting a cut has to re-derive the role rather than default to `body`: the first clip
        # of a film is an OPENER, and mislabelling it would change how S5 compiles it.
        role=(
            "hard_cut"
            if hard_cut
            else (
                ("opener" if clip.ordinal == 0 else "body")
                if clip.role == "hard_cut"
                else clip.role
            )
        ),
        # A cut has no occluder at all (V3 permits PARTIAL coverage only for a HARD_CUT because
        # there is nothing in between to cover), and a swapped device's occluder came from the
        # device that is no longer there.
        occluder=None,
        beat="",
        compiled_prompt="",
        chosen_by_user=True,
        advisories=_family_advisories(device, acknowledged=choice.acknowledged),
    )


def _family_advisories(
    device: DeviceOptionRecord | None, *, acknowledged: bool
) -> list[ViolationRecord]:
    """The one objection a storyboard record alone is enough to raise: V1 on the family.

    `rules._v1` checks `spec.device_family in BANNED_DEVICE_FAMILIES` before it looks at anything
    else, so this verdict needs no `PhotoFacts` — which is exactly why it is the only one here.
    Reported un-overridden until the user acknowledges it, because the screen has to show the
    warning *before* the button is pressed.
    """
    if device is None or not device.banned:
        return []
    rule = RULES["V1"]
    return [
        ViolationRecord(
            rule_id=rule.rule_id,
            severity=rule.severity.value,
            message=(
                f"device family {device.family!r} dissolves rather than occludes, so both scenes "
                f"stay visible through the transition — measured on {rule.evidence}"
            ),
            suggested_repair="pick an occluding device, or keep this one and acknowledge it",
            overridden=acknowledged,
        )
    ]


def _resegment(clips: list[ClipPlanRecord]) -> list[SegmentRecord]:
    """Split the route at hard cuts. Segments generate in parallel; clips chain within one.

    S4 owns the real rule — it also places boundaries on musical sections and caps a segment's
    length. This fake places only the boundaries a cut *forces*: a cut has no in-between frames, so
    the clip after it cannot chain from anything.
    """
    out: list[SegmentRecord] = []
    for clip in clips:
        if not out or (clip.role == "hard_cut" and out[-1].clip_ids):
            out.append(SegmentRecord(ordinal=len(out), clip_ids=[]))
        out[-1].clip_ids.append(clip.clip_id)
    return out


class RecordingJobLauncher(_Locked):
    """Records launches instead of running them. S6 replaces this in Wave 3."""

    def __init__(self) -> None:
        super().__init__()
        self.launched: list[LaunchRequest] = []
        self.cancelled: list[tuple[str, str]] = []
        self.resolutions: list[EscalationResolution] = []

    def launch(self, request: LaunchRequest) -> None:
        with self._lock:
            self.launched.append(request)

    def cancel(self, scope: TenantScope, job_id: str) -> None:
        with self._lock:
            self.cancelled.append((scope.tenant_id, job_id))

    def resolve_escalation(self, resolution: EscalationResolution) -> None:
        with self._lock:
            self.resolutions.append(resolution)
