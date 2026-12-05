"""Wire schemas — a direct transcription of `openapi.yaml` components.

`openapi.yaml` is frozen and read-only for this section (`docs/08 §1`). These models mirror it
field for field; where a body accepts an additive optional field the contract does not yet
document, it is marked and filed in `docs/ccr/`.

Response models set `exclude_none` at the route so an absent preview is an absent field rather
than a null, matching how the generated TypeScript client reads optionality.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .records import ClipRunStatus, JobStatus, PausedReason, ProjectStatus


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- requests ------------------------------------------------------------- #


class CreateProjectRequest(Wire):
    name: str
    policy_pack_id: str = "default"
    target_runtime_s: int = 165
    rights_attested: bool = Field(
        ...,
        description=(
            "Blocking. A false value is rejected — the attestation is the legal basis for "
            "processing photographs of identifiable people (docs/05)."
        ),
    )


class DriveFolderRequest(Wire):
    drive_folder_id: str


class CurationOverride(Wire):
    asset_id: str
    rule_id: str
    justification: str = ""


class ApproveCurationRequest(Wire):
    """Gate A. `reject` is an additive field not yet in `openapi.yaml` — see
    `docs/ccr/api-gate-reject-and-402.md`. Approval remains the default so a client written to the
    frozen contract behaves identically."""

    include_asset_ids: list[str] = Field(default_factory=list)
    exclude_asset_ids: list[str] = Field(default_factory=list)
    overrides: list[CurationOverride] = Field(default_factory=list)
    reject: bool = False
    reason: str = ""


class ApproveStoryboardRequest(Wire):
    """Gate B. `retry_budget_per_clip` has no default here on purpose.

    `openapi.yaml` documents a default of 2 *and* marks the field required, because attempts are
    billed and the cap is the user's only protection — it must be chosen, not defaulted silently
    (`docs/06 §5.2` ①). A rejection is the one case where it may be omitted.
    """

    retry_budget_per_clip: int | None = None
    accept_ceiling_credits: int | None = None
    overrides: dict[str, str] = Field(default_factory=dict)
    reject: bool = False
    reason: str = ""


class JoinChoiceBody(Wire):
    """The user's transition for one join (`AC-M2-17`).

    **Keyed by the two photos, never by clip ordinal.** Reordering the photos shifts every ordinal,
    so an ordinal-keyed choice silently reattaches to the wrong join — a film that plays and is
    wrong. The pair of photo ids *is* the join's identity.

    `device_id` is required by `openapi.yaml` but defaulted here, and the route rejects an omission
    by inspecting `model_fields_set`.

    **The original reason for that is gone; a better one remains.** It was written because letting
    pydantic raise returned FastAPI's own `detail` body at 422 where the contract promises
    `violations` — `errors.py` now wraps framework-level 422s, so that argument no longer holds and
    the workaround is removable. It is kept because removing it would cost the message: pydantic
    says *"body.join_choices.0.device_id: Field required"*, and the route says *"null means a
    deliberate hard cut and is not the same as saying nothing"* with a `suggested_repair` naming
    both legal answers. Omitting the field is the exact mistake a client makes when it thinks a
    cut is the absence of a device, so this is the one place worth spending a hand-written sentence.
    """

    from_photo: str
    to_photo: str
    device_id: str | None = Field(
        default=None,
        description=(
            "The device to use, or `null` for a deliberate hard cut. Nullable but **required** by "
            "the contract: `null` is a choice, not a missing value, and a client that omitted the "
            "field would otherwise be silently given a cut."
        ),
    )
    acknowledged: bool = Field(
        default=False,
        description=(
            "True once the user has seen this choice's warnings and kept it — the Understood "
            "button. Until then every objection is reported un-overridden, because the screen has "
            "to show them before the button is pressed."
        ),
    )


class EditStoryboardRequest(Wire):
    """Gate B's edit. Both fields are partial on purpose.

    An empty `photo_order` means "the planner's order stands", and an absent join keeps the
    planner's proposal — a user who changes one transition out of twenty-three does not have to
    restate the other twenty-two. An empty body is therefore a legal no-op re-plan.
    """

    photo_order: list[str] = Field(
        default_factory=list,
        description=(
            "The user's running order, as photo ids, used verbatim. Empty means the planner "
            "decides. A non-empty order must be a permutation of the route's photos: an unknown "
            "id, a repeat or an omission is rejected rather than repaired, because guessing at "
            "any of them drops a photo out of the user's film without saying so."
        ),
    )
    join_choices: list[JoinChoiceBody] = Field(default_factory=list)


class CreateJobRequest(Wire):
    project_id: str
    draft: bool = True


class RegenerateClipRequest(Wire):
    note: str = ""
    device_family: str = ""


class ResolveEscalationRequest(Wire):
    """`decision` is typed as a plain `str`, not the enum, on purpose.

    **Same correction as `JoinChoiceBody`.** This was written because pydantic's enum rejection
    returned FastAPI's `detail` shape where the contract promises `violations`; `errors.py` now
    wraps that, so the envelope argument is spent and the annotation could become
    `EscalationDecision`. It stays a `str` for what `_parse_decision` adds instead: pydantic says
    *"Input should be 'accept_as_is' or 'drop_clip'"* against a union it derived, while the route
    names the two legal values and, in `suggested_repair`, says what each one *does* — "keep the
    clip as generated" versus "remove the beat". Two values are the whole vocabulary of this
    endpoint and cost nothing to spell out; a client guessing between them spends credits to find
    out.
    """

    decision: str
    justification: str = ""


# --- responses ------------------------------------------------------------ #


class Project(Wire):
    """`current_job_id` is **absent**, never null, when no job is running.

    A null would let "no job" be misread as "a job with an empty id" by a client that only checks
    for the key. It is the only route back to a running job after a reload: `POST /jobs` is the one
    place a job id ever appears, there is no `GET /jobs`, and `status == generating` says a job
    exists but not which one — during the phase that spends money, in a product whose own preamble
    says a job can pause for days (AC-M2-16).
    """

    id: str
    name: str
    status: ProjectStatus
    policy_pack_id: str
    asset_count: int
    current_job_id: str | None = None


class PolicyFlag(Wire):
    rule_id: str
    severity: str
    reason: str
    auto_excluded: bool


class Asset(Wire):
    id: str
    thumbnail_url: str | None = None
    people_count: int
    faces_visible: bool
    setting: str
    tone: str | None = None
    quality_score: float
    policy_flags: list[PolicyFlag] = Field(default_factory=list)


class Curation(Wire):
    selected: list[Asset] = Field(default_factory=list)
    excluded: list[Asset] = Field(default_factory=list)


class Occluder(Wire):
    kind: str
    source_object: str
    entry: str
    brightness_class: str


class Violation(Wire):
    """A rule's objection, with its evidence.

    `evidence` is what makes a warning arguable rather than an instruction: AC-M2-18 asks for "this
    erased every head for 0.8s in clip 11", not "V8 failed". It is `RULES[rule_id].evidence` from
    the contracts, so it is the same sentence everywhere it appears, and it is absent for a rule id
    the contracts do not know.
    """

    rule_id: str
    severity: str
    message: str
    suggested_repair: str = ""
    overridden: bool = False
    clip_id: str | None = None
    evidence: str | None = None


class ClipPlan(Wire):
    """One row of the beat table — and one editable join.

    The last four fields are what the editor needs beyond a read-only beat table: which device is
    on this join, whether the user put it there, every objection to it with its evidence, and
    whether anything is still waiting on an Understood.
    """

    clip_id: str
    ordinal: int
    from_photo: str
    to_photo: str
    role: str
    duration_s: int
    device_family: str
    occluder: Occluder | None = None
    beat: str
    compiled_prompt: str
    device_id: str | None = Field(
        default=None,
        description=(
            "Which device this join uses. `null` on a `hard_cut` row is a deliberate cut, which "
            "uses no device; `null` on any other row means the planner named none."
        ),
    )
    chosen_by_user: bool = False
    advisories: list[Violation] = Field(default_factory=list)
    needs_acknowledgement: bool = False


class Segment(Wire):
    ordinal: int
    clip_ids: list[str]


class QuoteClip(Wire):
    clip_id: str
    credits_per_attempt: int
    ceiling_credits: int


class Quote(Wire):
    """Every figure states its basis (`openapi.yaml` Storyboard.quote).

    `ceiling_credits` is the worst case at `retry_budget_per_clip` *below*, not at an approved cap —
    no cap has been approved at GET time, and the cap is chosen in this same Gate B interaction. The
    reference route ceilings at 123 credits at a cap of 1 and 369 at a cap of 3, so one scalar
    cannot be the figure printed beside the selector that changes it.
    """

    #: Never above `ceiling_credits` at the same `retry_budget_per_clip`: a film cannot average
    #: more attempts per clip than the user permitted, so at a cap of 1 this is exactly one pass.
    expected_credits: int
    ceiling_credits: int
    currency_estimate: str
    retry_budget_per_clip: int
    retry_factor: float
    resolution: str
    per_clip: list[QuoteClip] = Field(default_factory=list)


class DeviceOption(Wire):
    """One transition the user may pick for any join.

    **`banned` does not mean unselectable** (`AC-M2-18`). `confetti_particles` and `light_bloom`
    produce the dissolve the owner rejected four times, so they carry the loudest `warning` in the
    product — and they are still the user's to pick. The list is never filtered: a device the screen
    cannot offer is one the user cannot argue with.
    """

    device_id: str
    family: str
    warning: str = ""
    occluder_kind: str = ""
    identity_safe: bool = False
    banned: bool = False
    dissolve_risk: str = "none"
    dead_hold_risk: str = "none"
    freeze_risk: str = "none"
    requires: list[str] = Field(default_factory=list)


class Storyboard(Wire):
    route: list[ClipPlan] = Field(default_factory=list)
    segments: list[Segment] = Field(default_factory=list)
    quote: Quote
    validation: list[Violation] = Field(default_factory=list)
    devices: list[DeviceOption] = Field(default_factory=list)


class Progress(Wire):
    clips_total: int
    clips_accepted: int
    clips_generating: int
    clips_escalated: int


class Spend(Wire):
    credits_consumed: int
    credits_reserved: int
    ceiling_credits: int


class QCMetric(Wire):
    name: str
    value: float
    threshold: float | None = None
    passed: bool
    severity: str


class QCSummary(Wire):
    verdict: str
    metrics: list[QCMetric] = Field(default_factory=list)


class ClipStatus(Wire):
    """`duration_s` x `credit_multiplier(resolution)` is the price of one attempt at this clip.

    Both are here so `regenerateClip` — a charged action that can 402 — is priceable from the `Job`
    payload alone. The duration previously existed only on `ClipPlan` in the Gate B storyboard: a
    different endpoint, for a project that may have been re-planned since (AC-M2-14).
    """

    clip_id: str
    status: ClipRunStatus
    attempt: int
    preview_url: str | None = None
    contact_sheet_url: str | None = None
    duration_s: int | None = None
    resolution: str | None = None
    qc: QCSummary | None = None


class Job(Wire):
    id: str
    project_id: str
    status: JobStatus
    paused_reason: PausedReason | None = None
    progress: Progress
    spend: Spend
    clips: list[ClipStatus] = Field(default_factory=list)


class EscalationOption(Wire):
    device_family: str
    description: str
    credit_cost: int


class Escalation(Wire):
    clip_id: str
    contact_sheet_url: str | None = None
    explanation: str
    options: list[EscalationOption] = Field(default_factory=list)


class Rendition(Wire):
    resolution: str
    bitrate_kbps: int
    codec: str
    url: str
    kind: str


class SubscriptionView(Wire):
    plan: str
    active: bool
    monthly_allowance: int
    renews_at: str | None = None


class CreditsView(Wire):
    settled: int
    available: int
    open_reservations: int
    subscription: SubscriptionView | None = None


class LedgerEntry(Wire):
    id: str
    ts: str
    delta_credits: int
    kind: str
    ref_type: str
    ref_id: str
    balance_after: int
    note: str = ""
