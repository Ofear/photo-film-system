"""Record -> wire projections.

Kept out of the routers so the mapping is testable on its own and so a route reads as policy
(authorise, mutate, respond) rather than as field copying. Media keys become signed URLs here and
nowhere else.
"""

from __future__ import annotations

from pfs_contracts.validation import RULES

from .billing.ledger import LedgerRow
from .billing.pricing import DRAFT_RESOLUTION
from .billing.subscriptions import Subscription
from .clock import iso
from .entitlements import FilmQuote
from .records import (
    AssetRecord,
    ClipPlanRecord,
    ClipRunStatus,
    ClipStatusRecord,
    CurationRecord,
    DeviceOptionRecord,
    EscalationRecord,
    JobRecord,
    ProjectRecord,
    RenditionRecord,
    StoryboardRecord,
    ViolationRecord,
)
from .schemas import (
    Asset,
    ClipPlan,
    ClipStatus,
    CreditsView,
    Curation,
    DeviceOption,
    Escalation,
    EscalationOption,
    Job,
    LedgerEntry,
    Occluder,
    PolicyFlag,
    Progress,
    Project,
    QCMetric,
    QCSummary,
    Quote,
    QuoteClip,
    Rendition,
    Segment,
    Spend,
    Storyboard,
    SubscriptionView,
    Violation,
)
from .signing import UrlSigner, sign_optional


def project_project(record: ProjectRecord, *, current_job_id: str | None = None) -> Project:
    """`current_job_id` is passed in rather than looked up here: a projection does not query.

    An empty string is normalised to `None` so it is omitted by `exclude_none` at the route — a
    present-but-empty id is worse than an absent one, because a client checking for the key would
    treat it as a job it can fetch.
    """
    return Project(
        id=record.id,
        name=record.name,
        status=record.status,
        policy_pack_id=record.policy_pack_id,
        asset_count=record.asset_count,
        current_job_id=current_job_id or None,
    )


def project_asset(record: AssetRecord, signer: UrlSigner, *, ttl_s: int) -> Asset:
    return Asset(
        id=record.id,
        thumbnail_url=sign_optional(signer, record.thumbnail_key, ttl_seconds=ttl_s),
        people_count=record.people_count,
        faces_visible=record.faces_visible,
        setting=record.setting,
        # An unclassified tone is omitted, never sent as "neutral": `openapi.yaml` enumerates five
        # real tones and none of them means "we could not tell".
        tone=None if record.tone is None else record.tone.value,
        quality_score=record.quality_score,
        policy_flags=[
            PolicyFlag(
                rule_id=f.rule_id,
                severity=f.severity.value,
                reason=f.reason,
                auto_excluded=f.auto_excluded,
            )
            for f in record.policy_flags
        ],
    )


def project_curation(
    curation: CurationRecord,
    assets: dict[str, AssetRecord],
    signer: UrlSigner,
    *,
    ttl_s: int,
) -> Curation:
    def pick(ids: list[str]) -> list[Asset]:
        return [
            project_asset(assets[a], signer, ttl_s=ttl_s) for a in ids if a in assets
        ]

    return Curation(
        selected=pick(curation.selected_asset_ids),
        excluded=pick(curation.excluded_asset_ids),
    )


def project_violation(record: ViolationRecord) -> Violation:
    """`evidence` is looked up, not carried, so one rule reads the same everywhere.

    `RULES[rule_id].evidence` is the contracts' own sentence — "clip 11 (0.8s headless)" — and it is
    what turns a warning into something a user can argue with (`AC-M2-18`). Absent rather than empty
    for a rule id the contracts do not know, which is how a section-local finding stays renderable.
    """
    rule = RULES.get(record.rule_id)
    return Violation(
        rule_id=record.rule_id,
        severity=record.severity,
        message=record.message,
        suggested_repair=record.suggested_repair,
        overridden=record.overridden,
        # Absent, not empty, for a finding about the film as a whole.
        clip_id=record.clip_id or None,
        evidence=None if rule is None else rule.evidence,
    )


def project_clip_plan(record: ClipPlanRecord) -> ClipPlan:
    return ClipPlan(
        clip_id=record.clip_id,
        ordinal=record.ordinal,
        from_photo=record.from_photo,
        to_photo=record.to_photo,
        role=record.role,
        duration_s=record.duration_s,
        device_family=record.device_family,
        occluder=(
            None
            if record.occluder is None
            else Occluder(
                kind=record.occluder.kind,
                source_object=record.occluder.source_object,
                entry=record.occluder.entry,
                brightness_class=record.occluder.brightness_class,
            )
        ),
        beat=record.beat,
        compiled_prompt=record.compiled_prompt,
        device_id=record.device_id,
        chosen_by_user=record.chosen_by_user,
        advisories=[project_violation(v) for v in record.advisories],
        # Derived on the record, not recomputed here: the screen and the approval gate must agree
        # about whether anything is still waiting on an Understood.
        needs_acknowledgement=record.needs_acknowledgement,
    )


def project_device_option(record: DeviceOptionRecord) -> DeviceOption:
    """Verbatim, and **never filtered**.

    A `banned` row (`confetti_particles`, `light_bloom`) is still selectable and carries the loudest
    warning (`AC-M2-18`). Dropping it here would be this section deciding for the user, which is the
    thing the 2026-08-20 policy reversal removed everywhere else.
    """
    return DeviceOption(
        device_id=record.device_id,
        family=record.family,
        warning=record.warning,
        occluder_kind=record.occluder_kind,
        identity_safe=record.identity_safe,
        banned=record.banned,
        dissolve_risk=record.dissolve_risk,
        dead_hold_risk=record.dead_hold_risk,
        freeze_risk=record.freeze_risk,
        requires=list(record.requires),
    )


def project_storyboard(record: StoryboardRecord, quote: FilmQuote) -> Storyboard:
    return Storyboard(
        route=[project_clip_plan(c) for c in sorted(record.clips, key=lambda c: c.ordinal)],
        segments=[
            Segment(ordinal=s.ordinal, clip_ids=list(s.clip_ids))
            for s in sorted(record.segments, key=lambda s: s.ordinal)
        ],
        quote=Quote(
            expected_credits=quote.expected,
            ceiling_credits=quote.ceiling,
            currency_estimate=quote.currency,
            retry_budget_per_clip=quote.retry_budget_per_clip,
            retry_factor=quote.retry_factor,
            resolution=quote.resolution,
            per_clip=[
                QuoteClip(
                    clip_id=c.clip_id,
                    credits_per_attempt=c.credits_per_attempt,
                    ceiling_credits=c.ceiling_credits,
                )
                for c in quote.per_clip
            ],
        ),
        validation=[project_violation(v) for v in record.validation],
        devices=[project_device_option(d) for d in record.devices],
    )


def _wire_resolution(resolution: str) -> str:
    """`openapi.yaml` enumerates `768p` and `2k`; the records spell them `768P` and `2K`."""
    return resolution.strip().lower()


def _clip_attempt_price_basis(
    clip: ClipStatusRecord,
    plan: ClipPlanRecord | None,
    *,
    draft: bool,
) -> tuple[int | None, str | None]:
    """The duration and resolution one attempt at this clip was (or would be) generated at.

    What the clip run itself recorded wins — a regeneration can be routed differently from the plan.
    Falling back to the storyboard plan plus the job's `draft` flag means the price is available on
    the very first poll, before any attempt has landed — which is when the regenerate dialog needs
    it.
    """
    duration_s = clip.duration_s if clip.duration_s is not None else (
        plan.duration_s if plan is not None else None
    )
    if clip.resolution:
        resolution: str | None = _wire_resolution(clip.resolution)
    elif draft:
        resolution = _wire_resolution(DRAFT_RESOLUTION)
    elif plan is not None:
        resolution = _wire_resolution(plan.resolution)
    else:
        resolution = None
    return duration_s, resolution


def project_job(
    record: JobRecord,
    spend: Spend,
    signer: UrlSigner,
    *,
    ttl_s: int,
    plans: dict[str, ClipPlanRecord] | None = None,
) -> Job:
    plans = plans or {}
    return Job(
        id=record.id,
        project_id=record.project_id,
        status=record.status,
        paused_reason=record.paused_reason,
        progress=Progress(
            clips_total=record.clips_total,
            clips_accepted=record.count(ClipRunStatus.ACCEPTED),
            clips_generating=record.count(ClipRunStatus.GENERATING, ClipRunStatus.QUEUED),
            clips_escalated=record.count(ClipRunStatus.ESCALATED),
        ),
        spend=spend,
        clips=[
            _project_clip_status(c, plans.get(c.clip_id), signer, ttl_s=ttl_s, draft=record.draft)
            for c in record.clips
        ],
    )


def _project_clip_status(
    record: ClipStatusRecord,
    plan: ClipPlanRecord | None,
    signer: UrlSigner,
    *,
    ttl_s: int,
    draft: bool,
) -> ClipStatus:
    duration_s, resolution = _clip_attempt_price_basis(record, plan, draft=draft)
    return ClipStatus(
        clip_id=record.clip_id,
        status=record.status,
        attempt=record.attempt,
        preview_url=sign_optional(signer, record.preview_key, ttl_seconds=ttl_s),
        contact_sheet_url=sign_optional(signer, record.contact_sheet_key, ttl_seconds=ttl_s),
        duration_s=duration_s,
        resolution=resolution,
        qc=(
            None
            if not record.qc_verdict
            else QCSummary(
                verdict=record.qc_verdict,
                metrics=[
                    QCMetric(
                        name=m.name,
                        value=m.value,
                        threshold=m.threshold,
                        passed=m.passed,
                        severity=m.severity,
                    )
                    for m in record.qc_metrics
                ],
            )
        ),
    )


def project_escalation(record: EscalationRecord, signer: UrlSigner, *, ttl_s: int) -> Escalation:
    return Escalation(
        clip_id=record.clip_id,
        contact_sheet_url=sign_optional(signer, record.contact_sheet_key, ttl_seconds=ttl_s),
        explanation=record.explanation,
        options=[
            EscalationOption(
                device_family=o.device_family,
                description=o.description,
                credit_cost=o.credit_cost,
            )
            for o in record.options
        ],
    )


def project_rendition(record: RenditionRecord, signer: UrlSigner, *, ttl_s: int) -> Rendition:
    return Rendition(
        resolution=record.resolution,
        bitrate_kbps=record.bitrate_kbps,
        codec=record.codec,
        url=signer.sign(record.storage_key, ttl_seconds=ttl_s),
        kind=record.kind,
    )


def project_ledger_row(row: LedgerRow) -> LedgerEntry:
    return LedgerEntry(
        id=row.id,
        ts=iso(row.ts),
        delta_credits=row.delta_credits,
        kind=row.kind.value,
        ref_type=row.ref_type,
        ref_id=row.ref_id,
        balance_after=row.balance_after,
        note=row.note,
    )


def project_credits(
    settled: int,
    available: int,
    open_reservations: int,
    subscription: Subscription | None,
    *,
    active: bool,
) -> CreditsView:
    return CreditsView(
        settled=settled,
        available=available,
        open_reservations=open_reservations,
        subscription=(
            None
            if subscription is None
            else SubscriptionView(
                plan=subscription.plan_id,
                active=active,
                monthly_allowance=subscription.monthly_allowance,
                renews_at=None if subscription.renews_at is None else iso(subscription.renews_at),
            )
        ),
    )
