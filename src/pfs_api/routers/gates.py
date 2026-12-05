"""The two human gates.

Gate A (curated set) is **mandatory and free**. It stays mandatory because the reference photo
folder held Memorial Day and memorial-ceremony photos alongside party shots (`CLAUDE.md` rule 8) —
no film ships unattended.

Gate B (storyboard + quote) is where free access ends (`docs/06 §5.0`). Reading the storyboard is
free; approving it is the paywall, because approval is the commitment to spend. Both gates may sit
for days (`docs/03 §3`), so nothing here expires an approval.

`OVERRIDABLE` is imported from the contracts rather than restated: V5/V7/V9 may be overridden by a
human with a justification; an override path on V1/V3/V6/V8 would let the dissolve, the fabricated
speech and the erased faces back in.
"""

from __future__ import annotations

from fastapi import APIRouter

from pfs_contracts.validation import OVERRIDABLE, RULES

from ..deps import Caller, Ctx
from ..errors import Conflict, ContractViolation, NotFound, ViolationPayload
from ..projections import project_curation, project_storyboard
from ..records import (
    GateApproval,
    JoinChoiceRecord,
    ProjectStatus,
    StoryboardEdit,
    StoryboardRecord,
)
from ..schemas import (
    ApproveCurationRequest,
    ApproveStoryboardRequest,
    Curation,
    EditStoryboardRequest,
    Storyboard,
)

router = APIRouter(tags=["gates"])

#: `openapi.yaml` POST /storyboard: minimum 1, maximum 3, and no silent default.
MIN_RETRY_BUDGET = 1
MAX_RETRY_BUDGET = 3


@router.get(
    "/projects/{projectId}/curation",
    response_model=Curation,
    response_model_exclude_none=True,
)
def get_curation(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> Curation:
    """Gate A's screen: the curated set with **explained** policy flags.

    The flags carry plain-language reasons ("excluded - appears to be a memorial ceremony"), not
    rule ids, because the person at this gate has to agree or disagree with a judgement.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)
    curation = ctx.curation.get(caller.scope, projectId)
    if curation is None:
        raise NotFound("curation", projectId)
    assets = {a.id: a for a in ctx.assets.for_project(caller.scope, projectId)}
    return project_curation(curation, assets, ctx.signer, ttl_s=ctx.url_ttl_s)


@router.post("/projects/{projectId}/curation")
def approve_curation(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    body: ApproveCurationRequest,
    ctx: Ctx,
    caller: Caller,
) -> dict[str, object]:
    """Approve Gate A, optionally overriding exclusions — or reject and go back for more photos.

    An override is recorded **with the actor and the timestamp**; a written justification is
    optional. That record is the point — a knowing override is a decision someone made and must
    be attributable later — and who-and-when carries it. What the person typed does not.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)
    curation = ctx.curation.get(caller.scope, projectId)
    if curation is None:
        raise NotFound("curation", projectId)

    # A justification is OPTIONAL (2026-08-20). Acknowledging the flag is enough: the actor and
    # the timestamp are still recorded, which is the attributable part. Demanding prose before
    # letting someone use their own photograph was the product arguing with its user.

    approval = ctx.gates.put(
        GateApproval(
            id=ctx.ids.next("gta"),
            tenant_id=caller.tenant_id,
            project_id=projectId,
            gate="a",
            approved=not body.reject,
            actor=caller.user_id,
            at=ctx.clock.now(),
            include_asset_ids=list(body.include_asset_ids),
            exclude_asset_ids=list(body.exclude_asset_ids),
            overrides={o.rule_id: o.justification for o in body.overrides},
            reason=body.reason,
        )
    )

    if body.reject:
        # Back for more photos. Nothing has been spent, so there is nothing to unwind.
        project.status = ProjectStatus.INGESTING
        ctx.projects.put(project)
        return {"approved": False, "status": project.status.value, "approval_id": approval.id}

    selected = [a for a in curation.selected_asset_ids if a not in set(body.exclude_asset_ids)]
    for asset_id in body.include_asset_ids:
        if asset_id not in selected:
            selected.append(asset_id)
    curation.selected_asset_ids = selected
    curation.excluded_asset_ids = [
        a
        for a in curation.excluded_asset_ids
        if a not in set(body.include_asset_ids)
    ] + [a for a in body.exclude_asset_ids if a not in curation.excluded_asset_ids]
    ctx.curation.put(curation)

    project.status = ProjectStatus.PLANNING
    ctx.projects.put(project)
    return {
        "approved": True,
        "status": project.status.value,
        "approval_id": approval.id,
        "selected_count": len(selected),
    }


@router.get(
    "/projects/{projectId}/storyboard",
    response_model=Storyboard,
    response_model_exclude_none=True,
)
def get_storyboard(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> Storyboard:
    """The highest-value screen — and **free** (`docs/06 §5.0`).

    Costs us only VLM calls, shows the user exactly what they are buying, and is therefore the best
    conversion point in the product. Reading it never touches the entitlement gate.

    The quote is priced here (`billing/pricing.py`) from the route S4 produced: expected credits at
    the historical retry factor, plus the hard ceiling at the attempt cap. The default cap of 2 is
    used for display only — approval requires an explicit choice.

    `validation` is V1-V9 only. V10/V11 depend on the resolved first frame, which for every clip
    after the first does not exist until the previous clip has been generated, so Gate B cannot
    promise them.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)
    storyboard = ctx.storyboards.get(caller.scope, projectId)
    if storyboard is None:
        raise NotFound("storyboard", projectId)
    if project.status is ProjectStatus.PLANNING:
        project.status = ProjectStatus.AWAITING_GATE_B
        ctx.projects.put(project)
    quote = ctx.quoter.quote(storyboard, retry_budget_per_clip=2)
    return project_storyboard(storyboard, quote)


@router.put(
    "/projects/{projectId}/storyboard",
    response_model=Storyboard,
    response_model_exclude_none=True,
)
def edit_storyboard(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    body: EditStoryboardRequest,
    ctx: Ctx,
    caller: Caller,
) -> Storyboard:
    """Save the user's edits to the storyboard, re-plan, and return the result. **Free.**

    The owner's answer to the routing problem (`AC-M2-17`,
    `docs/ccr/planning-identity-change-routes-are-unplannable.md`): the planner *proposes*, and this
    is where the user disposes. Reorder the photos, choose the transition for any join — including a
    device a rule objects to, and including a deliberate hard cut.

    Three things make it a re-plan rather than a field update, and they are why this returns the
    whole `Storyboard` rather than a 204:

    1. A changed running order changes which **pairs** of photos exist, so every clip after the
       first edit is a different join with a different prompt.
    2. Advisories are per join, so they have to be recomputed against the route the user now has.
    3. **The cost moves.** A device can change a clip's duration, so the quote is re-priced from the
       new route by the same `Quoter` `getStoryboard` uses. A screen that let the user rearrange the
       film and kept showing the old ceiling would be quoting a film they no longer have.

    Editing is **free**, deliberately: free access ends *exactly* at Gate B approval (`AC-M2-06b`),
    and approval is the commitment to spend. Charging for an edit would price the one screen whose
    whole purpose is to let a user fix a plan before they pay for it — and would put a paywall in
    front of "no, not that transition", which is the product blocking the user again.

    Refuses with 409 once Gate B has been approved: the approved ceiling was priced from that exact
    route, and a free edit afterwards would change the film the user is already committed to buying
    without re-quoting it. Reject Gate B and edit, which costs nothing.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)
    storyboard = ctx.storyboards.get(caller.scope, projectId)
    if storyboard is None:
        raise NotFound("storyboard", projectId)

    approval = ctx.gates.latest(caller.scope, projectId, "b")
    if approval is not None and approval.approved:
        raise Conflict(
            f"Gate B was already approved for project {projectId!r} at a ceiling of "
            f"{approval.accept_ceiling_credits} credits, which was priced from that exact route. "
            "Reject Gate B first (which costs nothing) and then edit."
        )

    for choice in body.join_choices:
        # `device_id: null` is a deliberate hard cut; an OMITTED `device_id` is a client that did
        # not say. Silently reading the second as the first would give a user a cut they never
        # asked for. Checked here rather than by making the field required so the 422 carries the
        # body this operation's contract promises — see `JoinChoiceBody`.
        if "device_id" not in choice.model_fields_set:
            raise ContractViolation.single(
                "gate_b.join_choice_device_required",
                f"the choice for join {choice.from_photo} -> {choice.to_photo} omits device_id; "
                "null means a deliberate hard cut and is not the same as saying nothing",
                repair='send "device_id": null for a hard cut, or a device_id from devices[]',
            )

    edit = StoryboardEdit(
        tenant_id=caller.tenant_id,
        project_id=projectId,
        actor=caller.user_id,
        photo_order=list(body.photo_order),
        join_choices=[
            JoinChoiceRecord(
                from_photo=c.from_photo,
                to_photo=c.to_photo,
                device_id=c.device_id,
                acknowledged=c.acknowledged,
            )
            for c in body.join_choices
        ],
    )
    try:
        replanned = ctx.replanner.replan(caller.scope, storyboard, edit)
    except ValueError as exc:
        # The re-planner refuses an edit it cannot honour rather than repairing it by guessing —
        # an omitted photo would otherwise vanish from the user's film with nobody saying so.
        raise ContractViolation.single(
            "gate_b.storyboard_edit",
            str(exc),
            repair="send a permutation of the route's photos and a known device_id per join",
        ) from exc

    ctx.storyboards.put(replanned)
    # The user's storyboard is now the storyboard: a later GET returns their route, not a
    # re-proposed one (`AC-M2-17`). Same status transition as GET, so an edit cannot leave the
    # project sitting in `planning` while a person is plainly at Gate B.
    if project.status is ProjectStatus.PLANNING:
        project.status = ProjectStatus.AWAITING_GATE_B
        ctx.projects.put(project)
    return project_storyboard(replanned, ctx.quoter.quote(replanned, retry_budget_per_clip=2))


@router.post("/projects/{projectId}/storyboard")
def approve_storyboard(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    body: ApproveStoryboardRequest,
    ctx: Ctx,
    caller: Caller,
) -> dict[str, object]:
    """Approve Gate B and commit to the attempt cap. **This is where free access ends.**

    Order matters: contract validity first (a 422 must not be masked by a 402), then the standing
    blocking violations, then the entitlement check. A user with no subscription and a broken plan
    should hear about the plan.

    The 402 here is required by `docs/06 §5.0` but is not declared on this path in `openapi.yaml`.
    Filed as `docs/ccr/api-gate-reject-and-402.md`; the body shape is the contract's own
    `PaymentRequired`, so a client that handles 402 on `POST /jobs` handles this one unchanged.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)
    storyboard = ctx.storyboards.get(caller.scope, projectId)
    if storyboard is None:
        raise NotFound("storyboard", projectId)

    if body.reject:
        ctx.gates.put(
            GateApproval(
                id=ctx.ids.next("gtb"),
                tenant_id=caller.tenant_id,
                project_id=projectId,
                gate="b",
                approved=False,
                actor=caller.user_id,
                at=ctx.clock.now(),
                reason=body.reason,
            )
        )
        # Rejecting Gate B costs nothing: no reservation exists yet, so nothing is unwound.
        project.status = ProjectStatus.PLANNING
        ctx.projects.put(project)
        return {"approved": False, "status": project.status.value}

    if body.retry_budget_per_clip is None:
        raise ContractViolation.single(
            "gate_b.retry_budget_required",
            "retry_budget_per_clip must be chosen explicitly: every attempt is billed, so the "
            "cap is the user's protection and cannot be defaulted silently",
            repair="send retry_budget_per_clip between 1 and 3",
        )
    budget = body.retry_budget_per_clip
    if not MIN_RETRY_BUDGET <= budget <= MAX_RETRY_BUDGET:
        raise ContractViolation.single(
            "gate_b.retry_budget_range",
            f"retry_budget_per_clip must be {MIN_RETRY_BUDGET}..{MAX_RETRY_BUDGET}, got {budget}",
        )

    _reject_unoverridable(body.overrides)
    _reject_standing_blockers(storyboard, body.overrides)

    quote = ctx.quoter.quote(storyboard, retry_budget_per_clip=budget)
    if body.accept_ceiling_credits is not None and body.accept_ceiling_credits < quote.ceiling:
        raise ContractViolation.single(
            "gate_b.ceiling_mismatch",
            f"the ceiling at a cap of {budget} is {quote.ceiling} credits, but "
            f"{body.accept_ceiling_credits} was accepted — the user must agree to the real "
            "worst case, not a smaller number",
            repair=f"re-confirm with accept_ceiling_credits={quote.ceiling}",
        )

    # The paywall. Authorises against `available`, and a refusal carries the shortfall.
    ctx.credits.authorize(caller.scope, quote.ceiling)

    ctx.gates.put(
        GateApproval(
            id=ctx.ids.next("gtb"),
            tenant_id=caller.tenant_id,
            project_id=projectId,
            gate="b",
            approved=True,
            actor=caller.user_id,
            at=ctx.clock.now(),
            overrides=dict(body.overrides),
            retry_budget_per_clip=budget,
            accept_ceiling_credits=quote.ceiling,
        )
    )
    project.status = ProjectStatus.AWAITING_GATE_B
    ctx.projects.put(project)
    return {
        "approved": True,
        "retry_budget_per_clip": budget,
        "expected_credits": quote.expected,
        "ceiling_credits": quote.ceiling,
    }


def _reject_unoverridable(overrides: dict[str, str]) -> None:
    """`openapi.yaml`: only V5/V7/V9 are overridable; anything else is rejected with 422."""
    offenders = sorted(set(overrides) - OVERRIDABLE)
    if offenders:
        raise ContractViolation(
            [
                ViolationPayload(
                    rule_id=rule_id,
                    severity="blocking",
                    message=(
                        f"{rule_id} is not overridable"
                        + (f" ({RULES[rule_id].prevents})" if rule_id in RULES else "")
                    ),
                    suggested_repair="repair the plan; this rule has no override path",
                )
                for rule_id in offenders
            ]
        )
    # No justification requirement (2026-08-20). An empty value means "understood" -- the user
    # clicked the acknowledgement rather than writing a note, and that is a complete answer.


def _reject_standing_blockers(storyboard: StoryboardRecord, overrides: dict[str, str]) -> None:
    """No approval while a BLOCKING violation stands unoverridden.

    Pre-spend validation is free and now protects the *user's* credits rather than ours
    (`docs/06 §5.2` ②), so letting a known-blocking plan through the gate would spend their money
    on a clip we already know will be rejected.
    """
    violations = storyboard.validation
    standing = [
        v
        for v in violations
        if v.severity == "blocking" and not v.overridden and v.rule_id not in overrides
    ]
    if standing:
        raise ContractViolation(
            [
                ViolationPayload(
                    rule_id=v.rule_id,
                    severity=v.severity,
                    message=v.message,
                    suggested_repair=v.suggested_repair,
                )
                for v in standing
            ]
        )
