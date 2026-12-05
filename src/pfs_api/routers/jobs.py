"""Jobs — submission, progress, cancellation, regeneration, escalations, renders.

Submission is enforcement point one of three (`docs/06 §5.0`). It does two things in one atomic
step:

1. **Authorises the whole film** against `available` — a job that cannot afford its own approved
   ceiling must not start, because with chaining a mid-film stop strands every clip after it.
2. **Reserves the first segment**, so the credits the first chain needs cannot be taken by a
   concurrent submission between this check and the orchestrator's first `submit()`.

Both inside one critical section (`CreditService.authorize_and_reserve`). Splitting them is exactly
how two concurrent jobs both pass a check and oversell.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from ..deps import Caller, Ctx
from ..errors import Conflict, ContractViolation, NotFound
from ..projections import project_escalation, project_job, project_rendition
from ..records import (
    ClipRunStatus,
    EscalationDecision,
    EscalationResolution,
    JobRecord,
    JobStatus,
    LaunchRequest,
    PausedReason,
    ProjectStatus,
)
from ..schemas import (
    CreateJobRequest,
    Escalation,
    Job,
    RegenerateClipRequest,
    Rendition,
    ResolveEscalationRequest,
    Spend,
)

router = APIRouter(tags=["jobs"])


@router.post(
    "/jobs",
    response_model=Job,
    status_code=status.HTTP_202_ACCEPTED,
    response_model_exclude_none=True,
)
def create_job(body: CreateJobRequest, ctx: Ctx, caller: Caller) -> Job:
    """Start generation. 402 with the shortfall if unentitled; 422 if Gate B is not approved."""
    project = ctx.projects.get(caller.scope, body.project_id)
    if project is None:
        raise NotFound("project", body.project_id)
    storyboard = ctx.storyboards.get(caller.scope, body.project_id)
    if storyboard is None:
        raise NotFound("storyboard", body.project_id)

    gate_a = ctx.gates.latest(caller.scope, body.project_id, "a")
    if gate_a is None or not gate_a.approved:
        raise ContractViolation.single(
            "gate_a.not_approved",
            "Gate A is mandatory: no film ships unattended",
            repair="approve the curated set at POST /projects/{projectId}/curation",
        )
    gate_b = ctx.gates.latest(caller.scope, body.project_id, "b")
    if gate_b is None or not gate_b.approved or gate_b.retry_budget_per_clip is None:
        raise ContractViolation.single(
            "gate_b.not_approved",
            "Gate B must be approved with an explicit retry budget before any generation",
            repair="approve the storyboard at POST /projects/{projectId}/storyboard",
        )

    _enforce_concurrency_limit(ctx, caller)

    budget = gate_b.retry_budget_per_clip
    quote = ctx.quoter.quote(storyboard, retry_budget_per_clip=budget, draft=body.draft)
    segment_id, segment_ceiling_credits = ctx.quoter.first_segment_ceiling(
        storyboard, retry_budget_per_clip=budget, draft=body.draft
    )

    job_id = ctx.ids.next("job")
    # Atomic: authorise the film, then take the first segment's reservation. A concurrent
    # submission racing this one finds the reservation already counted against `available`.
    reservation = ctx.credits.authorize_and_reserve(
        caller.scope,
        required_credits=quote.ceiling,
        reserve_credits=segment_ceiling_credits,
        job_id=job_id,
        segment_id=segment_id,
        estimate_basis={
            "clips": len(quote.clips),
            "retry_budget_per_clip": budget,
            "draft": body.draft,
            "first_pass_credits": quote.first_pass,
            "film_ceiling_credits": quote.ceiling,
            "segment_id": segment_id,
        },
    )

    job = ctx.jobs.put(
        JobRecord(
            id=job_id,
            tenant_id=caller.tenant_id,
            project_id=body.project_id,
            status=JobStatus.GENERATING,
            created_at=ctx.clock.now(),
            draft=body.draft,
            retry_budget_per_clip=budget,
            ceiling_credits=quote.ceiling,
            clips=[],
        )
    )
    ctx.launcher.launch(
        LaunchRequest(
            job_id=job.id,
            tenant_id=caller.tenant_id,
            project_id=body.project_id,
            draft=body.draft,
            retry_budget_per_clip=budget,
            ceiling_credits=quote.ceiling,
            reservation_id=reservation.id,
        )
    )
    project.status = ProjectStatus.GENERATING
    ctx.projects.put(project)
    return _job_view(ctx, caller, job)


@router.get("/jobs/{jobId}", response_model=Job, response_model_exclude_none=True)
def get_job(
    jobId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> Job:
    """Per-stage progress, per-clip status and **live spend**.

    Live spend is not decoration: every auto-retry now spends the user's money, so visibility
    during generation is part of their protection (`docs/06 §5.2` ①).
    """
    job = ctx.jobs.get(caller.scope, jobId)
    if job is None:
        raise NotFound("job", jobId)
    return _job_view(ctx, caller, job)


@router.delete("/jobs/{jobId}", status_code=status.HTTP_202_ACCEPTED)
def cancel_job(
    jobId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> dict[str, object]:
    """Cancel, and **release the open reservations**.

    Credits already consumed stay consumed — the vendor billed us for those generations and billing
    is full pass-through. What is released is only what was reserved and never spent; leaving it
    open would sequester a tenant's credits behind a job nobody is waiting for.
    """
    job = ctx.jobs.get(caller.scope, jobId)
    if job is None:
        raise NotFound("job", jobId)
    released = ctx.credits.release_job(caller.scope, jobId, note="job cancelled")
    job.status = JobStatus.CANCELLED
    ctx.jobs.put(job)
    ctx.launcher.cancel(caller.scope, jobId)
    return {"status": job.status.value, "credits_released": released}


@router.post(
    "/jobs/{jobId}/clips/{clipId}/regenerate",
    status_code=status.HTTP_202_ACCEPTED,
)
def regenerate_clip(
    jobId: str,  # camelCase path parameter, fixed by openapi.yaml
    clipId: str,  # camelCase path parameter, fixed by openapi.yaml
    body: RegenerateClipRequest,
    ctx: Ctx,
    caller: Caller,
) -> dict[str, object]:
    """Regenerate one clip. **Charged** — this is taste, not a defect (`docs/06 §5.2`).

    Same gate as submission, scoped to one clip, and the reservation is taken atomically for the
    same reason.
    """
    job = ctx.jobs.get(caller.scope, jobId)
    if job is None:
        raise NotFound("job", jobId)
    storyboard = ctx.storyboards.get(caller.scope, job.project_id)
    if storyboard is None:
        raise NotFound("storyboard", job.project_id)
    if not any(c.clip_id == clipId for c in storyboard.clips):
        raise NotFound("clip", clipId)

    required = ctx.quoter.clip_ceiling(
        storyboard,
        clipId,
        retry_budget_per_clip=job.retry_budget_per_clip,
        draft=job.draft,
    )
    reservation = ctx.credits.authorize_and_reserve(
        caller.scope,
        required_credits=required,
        reserve_credits=required,
        job_id=jobId,
        segment_id=f"regen:{clipId}",
        estimate_basis={"clip_id": clipId, "reason": "user-requested regeneration"},
    )
    ctx.launcher.launch(
        LaunchRequest(
            job_id=jobId,
            tenant_id=caller.tenant_id,
            project_id=job.project_id,
            draft=job.draft,
            retry_budget_per_clip=job.retry_budget_per_clip,
            ceiling_credits=required,
            reservation_id=reservation.id,
            clip_id=clipId,
            note=body.note,
            device_family=body.device_family,
        )
    )
    for clip in job.clips:
        if clip.clip_id == clipId:
            clip.status = ClipRunStatus.QUEUED
    ctx.jobs.put(job)
    return {
        "accepted": True,
        "clip_id": clipId,
        "reservation_id": reservation.id,
        "credits_reserved": required,
    }


#: What each decision leaves the clip in. `openapi.yaml` ClipStatus.status has no `dropped` member,
#: and `rejected` is precisely a clip that will not appear in the film — but a dropped clip is
#: *settled*, not outstanding, so it must not be retried and must not hold the film open.
_CLIP_STATUS_AFTER: dict[EscalationDecision, ClipRunStatus] = {
    EscalationDecision.ACCEPT_AS_IS: ClipRunStatus.ACCEPTED,
    EscalationDecision.DROP_CLIP: ClipRunStatus.REJECTED,
}


@router.post("/jobs/{jobId}/clips/{clipId}/escalation")
def resolve_escalation(
    jobId: str,  # camelCase path parameter, fixed by openapi.yaml
    clipId: str,  # camelCase path parameter, fixed by openapi.yaml
    body: ResolveEscalationRequest,
    ctx: Ctx,
    caller: Caller,
) -> dict[str, object]:
    """Resolve an escalation **without generating, and without charging**.

    This is the one write on the free side of the paywall that is not an upload or a gate, and that
    is the entire point of it. Before it existed the only way to clear an escalation was
    `regenerateClip`, which is charged — so a user had to spend money to say "this clip is fine".
    AC-G-04 requires exactly that judgement to be possible: `clip_14` (41% frozen) and `clip_16b`
    (0.67s of black) are in the reference film *because* a human looked at them and accepted them.
    Nothing is generated, so nothing is charged and nothing is reserved (AC-M2-15).

    Three deliberate choices:

    * **The QC verdict is not rewritten to `pass`.** The clip was accepted *despite* the
      measurement; erasing it would erase why the decision was needed at all.
    * **The judgement is recorded with its actor and justification**, on the ledger at zero credits.
      A human overriding a machine verdict has to be attributable later — the same reason a Gate A
      policy override is recorded.
    * **A clip with nothing to resolve is a 409**, never a silent 200. Resolving something that
      needs no resolution would tell the client a decision landed when none did.

    Either decision un-pauses the job: this is the decision its state machine was waiting on. It
    stays paused if *another* clip is still escalated — one answer does not settle two questions.
    """
    job = ctx.jobs.get(caller.scope, jobId)
    if job is None:
        raise NotFound("job", jobId)

    decision = _parse_decision(body.decision)

    clip = next((c for c in job.clips if c.clip_id == clipId), None)
    if clip is None:
        raise NotFound("clip", clipId)

    open_escalations = {e.clip_id for e in ctx.escalations.for_job(caller.scope, jobId)}
    already = ctx.escalation_resolutions.for_clip(caller.scope, jobId, clipId)
    if already is not None:
        raise Conflict(
            f"clip {clipId!r} was already resolved as {already.decision.value!r} by "
            f"{already.actor}; a judgement on the record is not re-decided"
        )
    if clip.status is not ClipRunStatus.ESCALATED or clipId not in open_escalations:
        raise Conflict(
            f"clip {clipId!r} is not escalated (status {clip.status.value!r}), so there is nothing "
            "to resolve"
        )

    resolution = EscalationResolution(
        id=ctx.ids.next("esr"),
        tenant_id=caller.tenant_id,
        job_id=jobId,
        clip_id=clipId,
        decision=decision,
        actor=caller.user_id,
        at=ctx.clock.now(),
        justification=body.justification,
    )
    # Zero credits, so no authorisation and no reservation — but a row, because the row *is* the
    # audit trail for a human overruling the QC engine.
    row = ctx.credits.record_escalation_resolution(
        caller.scope,
        resolution_id=resolution.id,
        job_id=jobId,
        clip_id=clipId,
        decision=decision.value,
        actor=caller.user_id,
        justification=body.justification,
    )
    resolution.ledger_row_id = row.id
    ctx.escalation_resolutions.put(resolution)

    clip.status = _CLIP_STATUS_AFTER[decision]
    _unpause_if_nothing_else_is_waiting(ctx, caller, job)
    ctx.jobs.put(job)
    ctx.launcher.resolve_escalation(resolution)

    return {
        "resolved": True,
        "clip_id": clipId,
        "decision": decision.value,
        "clip_status": clip.status.value,
        "job_status": job.status.value,
        "credits_charged": 0,
        "resolution_id": resolution.id,
        "ledger_row_id": row.id,
    }


def _parse_decision(value: str) -> EscalationDecision:
    """422 with the contract's own `violations` body, listing the legal values.

    A bare "invalid enum" leaves a client guessing; the two legal values are the whole vocabulary of
    this endpoint and cost nothing to name.
    """
    try:
        return EscalationDecision(value)
    except ValueError:
        raise ContractViolation.single(
            "escalation.decision",
            f"{value!r} is not a resolution; choose one of "
            f"{[d.value for d in EscalationDecision]}",
            repair=(
                "send accept_as_is to keep the clip as generated, or drop_clip to remove the beat"
            ),
        ) from None


def _unpause_if_nothing_else_is_waiting(ctx: Ctx, caller: Caller, job: JobRecord) -> None:
    """Un-pause only when no clip is still escalated.

    The job pauses at `awaiting_input` because *some* decision is outstanding, so resuming it while
    another clip still waits would hand it back to the orchestrator with work it cannot do — and a
    pause for `balance` or `provider_outage` is not this endpoint's to clear at all.
    """
    if job.status is not JobStatus.PAUSED or job.paused_reason is not PausedReason.AWAITING_INPUT:
        return
    if any(c.status is ClipRunStatus.ESCALATED for c in job.clips):
        return
    job.status = JobStatus.GENERATING
    job.paused_reason = None


@router.get(
    "/jobs/{jobId}/escalations",
    response_model=list[Escalation],
    response_model_exclude_none=True,
)
def list_escalations(
    jobId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> list[Escalation]:
    """Clips that hit the retry cap and need a decision.

    Hitting the cap escalates — it never silently continues, because continuing would spend the
    user's money past the number they approved (`docs/06 §5.2` ①).

    Only clips that still **need** a decision: an escalation a human has already resolved is
    filtered out, because the list's whole meaning is the outstanding queue. Leaving a resolved one
    in would make the film look unfinishable and invite a second, contradictory judgement.
    """
    job = ctx.jobs.get(caller.scope, jobId)
    if job is None:
        raise NotFound("job", jobId)
    resolved = {r.clip_id for r in ctx.escalation_resolutions.for_job(caller.scope, jobId)}
    return [
        project_escalation(e, ctx.signer, ttl_s=ctx.url_ttl_s)
        for e in ctx.escalations.for_job(caller.scope, jobId)
        if e.clip_id not in resolved
    ]


@router.get("/jobs/{jobId}/renders", response_model=list[Rendition])
def list_renders(
    jobId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> list[Rendition]:
    """Delivered renditions and the editor-project export, as short-lived signed URLs."""
    job = ctx.jobs.get(caller.scope, jobId)
    if job is None:
        raise NotFound("job", jobId)
    return [
        project_rendition(r, ctx.signer, ttl_s=ctx.url_ttl_s)
        for r in ctx.renditions.for_job(caller.scope, jobId)
    ]


def _enforce_concurrency_limit(ctx: Ctx, caller: Caller) -> None:
    """Concurrency is a subscription-tier gate (`docs/06 §5.1`, the tiers row).

    Refused as a 422 rather than a 402: the account is entitled, the *plan* is not, and offering a
    top-up would be the wrong remedy. A running job also holds a reservation, so unbounded fan-out
    would sequester a tenant's whole balance behind work nobody is waiting on.
    """
    subscription = ctx.credits.subscription(caller.scope)
    if subscription is None:
        return  # the entitlement gate will refuse this with a 402 and a shortfall
    limit = subscription.plan.max_concurrent_jobs
    running = len(ctx.jobs.active(caller.scope))
    if running >= limit:
        raise ContractViolation.single(
            "plan.concurrency",
            f"the {subscription.plan.name} plan allows {limit} concurrent job(s); {running} are "
            "already running",
            repair="wait for a running job to finish, cancel one, or move to a higher tier",
        )


def _job_view(ctx: Ctx, caller: Caller, job: JobRecord) -> Job:
    spend = ctx.credits.job_spend(caller.scope, job.id, ceiling_credits=job.ceiling_credits)
    # The route is read only to price an attempt: `duration_s` x multiplier(`resolution`) is what a
    # client needs to name the cost of a regeneration before confirming it (AC-M2-14). A job whose
    # storyboard has since been re-planned simply reports what its own clip runs recorded.
    storyboard = ctx.storyboards.get(caller.scope, job.project_id)
    plans = {} if storyboard is None else {c.clip_id: c for c in storyboard.clips}
    return project_job(
        job,
        Spend(
            credits_consumed=spend.credits_consumed,
            credits_reserved=spend.credits_reserved,
            ceiling_credits=spend.ceiling_credits,
        ),
        ctx.signer,
        ttl_s=ctx.url_ttl_s,
        plans=plans,
    )
