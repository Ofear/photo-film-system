"""Records the API stores, and read models it is *given*.

Two kinds of thing live here and the split is the section boundary:

**Owned by S9** — tenants, users, projects, consent records, gate approvals, assets-as-rows, and
everything in `billing/`. The API creates and mutates these.

**Read models produced elsewhere** — `CurationRecord` (S3), `StoryboardRecord` (S4),
`JobRecord`/`ClipStatusRecord`/`EscalationRecord` (S6/S7), `RenditionRecord` (S8). The API only
projects them onto the HTTP contract. It holds no opinion about how a route is chosen, how an
occluder is judged or how a clip is compiled — that is why none of these carry behaviour beyond
what a projection needs.

Storage **keys** are stored, never URLs. A URL is minted per request with a TTL by `signing.py`;
persisting one would mean persisting a credential.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from pfs_contracts.domain import PolicyFlag, Tone


class ProjectStatus(StrEnum):
    """Frozen by `openapi.yaml` components.schemas.Project.status."""

    CREATED = "created"
    INGESTING = "ingesting"
    AWAITING_GATE_A = "awaiting_gate_a"
    PLANNING = "planning"
    AWAITING_GATE_B = "awaiting_gate_b"
    GENERATING = "generating"
    COMPLETE = "complete"
    FAILED = "failed"


class JobStatus(StrEnum):
    """Frozen by `openapi.yaml` components.schemas.Job.status."""

    CREATED = "created"
    PLANNING = "planning"
    AWAITING_GATE_A = "awaiting_gate_a"
    AWAITING_GATE_B = "awaiting_gate_b"
    GENERATING = "generating"
    ASSEMBLING = "assembling"
    DELIVERING = "delivering"
    COMPLETE = "complete"
    PAUSED = "paused"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PausedReason(StrEnum):
    BALANCE = "balance"
    PROVIDER_OUTAGE = "provider_outage"
    AWAITING_INPUT = "awaiting_input"


class ClipRunStatus(StrEnum):
    PLANNED = "planned"
    QUEUED = "queued"
    GENERATING = "generating"
    QC = "qc"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    ESCALATED = "escalated"


@dataclass
class ConsentRecord:
    """`rights_attested` is blocking (`openapi.yaml` POST /projects).

    Recorded with the actor and the moment, because the attestation is the legal basis for
    processing photographs of identifiable people (`docs/05`). An attestation nobody can attribute
    is not an attestation.
    """

    id: str
    tenant_id: str
    project_id: str
    attested_by: str
    attested_at: datetime
    rights_attested: bool = True


@dataclass
class ProjectRecord:
    id: str
    tenant_id: str
    name: str
    policy_pack_id: str
    target_runtime_s: int
    status: ProjectStatus
    created_at: datetime
    created_by: str
    asset_count: int = 0


@dataclass
class AssetRecord:
    """One photo as Gate A needs to show it.

    `policy_flags` are the contract's own `PolicyFlag` values, not a local copy. Policy supplies
    them, curation applies them, and this section only renders them — so the `reason` string travels
    with the flag rather than being composed here. An exclusion the user cannot read is one they can
    only accept or fight blindly, which makes an override an unknowing act.

    `tone` is `None` when analysis could not classify the photo. That is deliberately not defaulted
    to `neutral`: the conservative-bias rule (`docs/05 §2.1`) excludes an unclassified photo, and a
    default of `neutral` would quietly turn "we don't know" into "it's fine".
    """

    id: str
    tenant_id: str
    project_id: str
    thumbnail_key: str = ""
    people_count: int = 0
    faces_visible: bool = False
    setting: str = ""
    tone: Tone | None = None
    quality_score: float = 0.0
    policy_flags: list[PolicyFlag] = field(default_factory=list)
    deleted: bool = False
    deleted_reason: str = ""


@dataclass
class CurationRecord:
    """Gate A's content. Produced by S3."""

    project_id: str
    tenant_id: str
    selected_asset_ids: list[str] = field(default_factory=list)
    excluded_asset_ids: list[str] = field(default_factory=list)


@dataclass
class GateApproval:
    """One approval or rejection of a gate, with the actor. Days may pass between gates."""

    id: str
    tenant_id: str
    project_id: str
    gate: str  # "a" | "b"
    approved: bool
    actor: str
    at: datetime
    include_asset_ids: list[str] = field(default_factory=list)
    exclude_asset_ids: list[str] = field(default_factory=list)
    overrides: dict[str, str] = field(default_factory=dict)
    retry_budget_per_clip: int | None = None
    accept_ceiling_credits: int | None = None
    reason: str = ""


@dataclass
class OccluderView:
    kind: str
    source_object: str
    entry: str
    brightness_class: str


@dataclass
class ClipPlanRecord:
    """One row of the beat table. Produced by S4; the API prices it and shows it.

    The last four fields are what makes Gate B *editable* rather than only approvable
    (`AC-M2-17`, `AC-M2-18`). They mirror `pfs_planning.planner.PlannedClip` field for field —
    `device_id`, `chosen_by_user`, `advisories`, `needs_acknowledgement` — because the screen has
    to show which transition is on this join, whether the user put it there, and every objection
    the rules have to it.
    """

    clip_id: str
    ordinal: int
    duration_s: int
    resolution: str = "2K"
    from_photo: str = ""
    to_photo: str = ""
    role: str = "body"
    device_family: str = ""
    beat: str = ""
    compiled_prompt: str = ""
    occluder: OccluderView | None = None

    #: Which device the join uses. `None` on a `role == "hard_cut"` row is a **deliberate cut**,
    #: which uses no device; `None` on any other row means S4 did not name one. The role is what
    #: disambiguates the two — a cut is a choice, an unnamed device is missing data.
    device_id: str | None = None
    #: True when this transition came from the user rather than from the planner. Kept so the
    #: screen can say "you chose this" instead of blaming the system for it.
    chosen_by_user: bool = False
    #: Rules this clip breaks, carried rather than raised. A user's choice is honoured even when a
    #: rule objects (`AC-M2-18`); what they are owed is every objection with its evidence.
    advisories: list[ViolationRecord] = field(default_factory=list)

    @property
    def needs_acknowledgement(self) -> bool:
        """Mirrors `PlannedClip.needs_acknowledgement`: something objects and nobody has said
        "Understood" yet. One button clears it (`AC-M2-18`)."""
        return bool(self.advisories) and not all(v.overridden for v in self.advisories)


@dataclass
class SegmentRecord:
    ordinal: int
    clip_ids: list[str]


@dataclass
class ViolationRecord:
    """`clip_id` is empty for a finding about the film as a whole.

    It is carried rather than parsed back out of `message`: substring-matching an id out of the
    text takes the id mentioned *first* as the subject, so "clip_15 repeats a family within 3 clips
    of clip_14" would be attributed to clip_14 — the wrong Gate B row (`openapi.yaml`
    components.schemas.Violation.clip_id).
    """

    rule_id: str
    severity: str
    message: str
    suggested_repair: str = ""
    overridden: bool = False
    clip_id: str = ""


@dataclass
class DeviceOptionRecord:
    """One transition the user may pick, as the storyboard editor needs to render it.

    A projection of one row of S4's device library (`pfs_planning.devices.DEVICE_LIBRARY`), which
    is *measured* data — the three risk levels are numbers from making one film, not taste. The API
    therefore never authors a row and never edits one; it shows what it is given.

    **Nothing here is filtered, and `banned` does not mean unselectable** (`AC-M2-18`). The two
    `BANNED_DEVICE_FAMILIES` rows (`confetti_particles`, `light_bloom`) produce the dissolve the
    owner rejected four times, so they carry the loudest `warning` in the product — and they are
    still the user's to pick. "We are not the model, we are only using it" applies to our own
    device library too. A device the screen cannot offer is one the user cannot argue with.
    """

    device_id: str
    family: str
    #: Plain language, for a person deciding. Authored by whoever owns the row (S4), never here:
    #: a warning the API composed would be the API holding an opinion about a transition.
    warning: str = ""
    occluder_kind: str = ""
    #: Can this device carry a change between two different groups of people (V8)?
    identity_safe: bool = False
    #: `family in BANNED_DEVICE_FAMILIES`. Selectable anyway — see the class docstring.
    banned: bool = False
    dissolve_risk: str = "none"
    dead_hold_risk: str = "none"
    freeze_risk: str = "none"
    #: What the two photos must contain for the device to be honest, as tokens. Empty means the
    #: device fits any pair.
    requires: list[str] = field(default_factory=list)


@dataclass
class JoinChoiceRecord:
    """The user's transition for one join. Mirrors `pfs_planning.planner.JoinChoice`.

    **Keyed by the two photos, never by clip ordinal.** A user who reorders the photos shifts every
    ordinal, so ordinal-keyed choices silently reattach to the wrong joins — the class of bug that
    produces a film that plays and is wrong. The pair of photo ids *is* the join's identity.
    """

    from_photo: str
    to_photo: str
    #: `None` is a deliberate **hard cut**, which is a legitimate choice and uses no device. It is
    #: not a missing value, which is why the wire field is nullable-but-required.
    device_id: str | None = None
    #: True once the user has seen this choice's warnings and kept it. Until then the objections
    #: are reported un-overridden, because the screen has to show them *before* the button is
    #: pressed — that is the whole point of the button.
    acknowledged: bool = False


@dataclass
class StoryboardEdit:
    """What the user changed at Gate B, on its way to a re-plan (`AC-M2-17`).

    Both fields are partial on purpose. An empty `photo_order` means "the planner's order stands",
    and an absent join keeps the planner's proposal — a user who changes one transition out of
    twenty-three does not have to restate the other twenty-two.
    """

    tenant_id: str
    project_id: str
    actor: str
    photo_order: list[str] = field(default_factory=list)
    join_choices: list[JoinChoiceRecord] = field(default_factory=list)


@dataclass
class StoryboardRecord:
    """Gate B's content minus the quote — the API computes the quote (`billing/pricing.py`).

    `validation` carries STATIC rules only. V10/V11 depend on the resolved first frame, which for
    every clip after the first does not exist until the previous clip has been generated, so Gate B
    cannot promise them (`openapi.yaml` GET /storyboard, `docs/CLAUDE.md`).

    `devices` is the catalogue the editor offers for any join. It travels with the storyboard
    rather than being fetched from a second endpoint because it is *this* film's option list, and
    because the API must not hold its own copy of a measured table
    (`docs/ccr/api-storyboard-editing-needs-a-replan-port.md`).
    """

    project_id: str
    tenant_id: str
    clips: list[ClipPlanRecord] = field(default_factory=list)
    segments: list[SegmentRecord] = field(default_factory=list)
    validation: list[ViolationRecord] = field(default_factory=list)
    retry_factor: float | None = None
    devices: list[DeviceOptionRecord] = field(default_factory=list)


@dataclass
class QCMetricRecord:
    name: str
    value: float
    threshold: float | None = None
    passed: bool = True
    severity: str = "cosmetic"


@dataclass
class ClipStatusRecord:
    """One clip's run state.

    `duration_s`/`resolution` describe **what was actually generated**, which is not always what the
    storyboard planned — a regeneration can be routed to a different device family or a different
    resolution. They are optional because S6 fills them in as attempts land; the projection falls
    back to the storyboard plan and the job's `draft` flag so the price of a regeneration is
    computable from the `Job` payload alone (`openapi.yaml` ClipStatus.duration_s, AC-M2-14).
    """

    clip_id: str
    status: ClipRunStatus = ClipRunStatus.PLANNED
    attempt: int = 0
    preview_key: str = ""
    contact_sheet_key: str = ""
    qc_verdict: str = ""
    qc_metrics: list[QCMetricRecord] = field(default_factory=list)
    duration_s: int | None = None
    resolution: str | None = None


@dataclass
class JobRecord:
    id: str
    tenant_id: str
    project_id: str
    status: JobStatus
    created_at: datetime
    draft: bool = True
    retry_budget_per_clip: int = 2
    ceiling_credits: int = 0
    paused_reason: PausedReason | None = None
    clips: list[ClipStatusRecord] = field(default_factory=list)

    @property
    def clips_total(self) -> int:
        return len(self.clips)

    def count(self, *statuses: ClipRunStatus) -> int:
        return sum(1 for c in self.clips if c.status in statuses)


@dataclass
class EscalationOption:
    device_family: str
    description: str
    credit_cost: int


@dataclass
class EscalationRecord:
    """A clip that hit the retry cap. It never silently continues (`docs/06 §5.2` ①)."""

    clip_id: str
    tenant_id: str
    job_id: str
    explanation: str
    contact_sheet_key: str = ""
    options: list[EscalationOption] = field(default_factory=list)


class EscalationDecision(StrEnum):
    """Frozen by `openapi.yaml` POST /jobs/{jobId}/clips/{clipId}/escalation, `decision`.

    Both outcomes are **free**: nothing is generated, so nothing is charged. Before they existed the
    only way to clear an escalation was `regenerateClip`, which is charged — so a user had to spend
    money to say "this clip is fine" (`docs/ccr/web-cannot-find-a-projects-job.md` §2).
    """

    ACCEPT_AS_IS = "accept_as_is"
    DROP_CLIP = "drop_clip"


@dataclass
class EscalationResolution:
    """A human's decision on a clip the QC engine escalated. **Owned by S9.**

    Recorded with the actor and the justification, because `accept_as_is` is a person overriding a
    machine verdict on the record: AC-G-04 keeps `clip_14` (41% frozen) and `clip_16b` (0.67s of
    black) in the reference film on exactly those grounds, and a judgement nobody can attribute is
    not a judgement. The QC verdict itself is **not** rewritten to `pass` — the clip was accepted
    *despite* the measurement, and erasing it would erase why the decision was needed.
    """

    id: str
    tenant_id: str
    job_id: str
    clip_id: str
    decision: EscalationDecision
    actor: str
    at: datetime
    justification: str = ""
    ledger_row_id: str = ""


@dataclass
class RenditionRecord:
    tenant_id: str
    job_id: str
    resolution: str
    bitrate_kbps: int
    codec: str
    storage_key: str
    kind: str = "master"


@dataclass
class LaunchRequest:
    """What the API hands the orchestrator. Deliberately thin — ids and the approved cap only.

    If this grew a route, a spec or a prompt, the API would have started containing pipeline
    internals, which is the one thing this section must not do.
    """

    job_id: str
    tenant_id: str
    project_id: str
    draft: bool
    retry_budget_per_clip: int
    ceiling_credits: int
    reservation_id: str
    clip_id: str | None = None  # set for a single-clip regeneration
    note: str = ""
    device_family: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
