"""The real `Replanner`: a Gate B edit answered by S4 instead of by a local bridge.

`pfs_api.repositories.Replanner` is the API's front door for a storyboard edit, and the API
never plans. `pfs_api.memory.LocalReplanner` stands in for this and is deliberately *poorer* than
reality — it says so itself, and names its two limits
(`docs/ccr/api-storyboard-editing-needs-a-replan-port.md`):

1. It cannot re-run `validate_static`, so the only objection it can raise is V1's ban on the
   PARTICLE/EFFECT family, the one clause that reads the family alone. **Fixed here**: the real
   planner runs every STATIC rule over every clip it builds, and `storyboard_from_plan` re-runs
   them again over the finished plan with `validate_plan`.
2. It clears `occluder`, `beat` and `compiled_prompt` on a join the user changed rather than
   carrying prose written for a different transition. **Fixed here** as far as anything can fix
   it: the occluder is the planner's own, and S5's real compiler is asked for new prose. A
   chained clip still compiles to nothing, because its opening has to be written from the
   previous clip's real ending and that does not exist until generation runs.

What the port cannot supply, and why this module takes it as an argument: `replan` is handed a
`StoryboardRecord`, and a `PlanRequest` needs the curated `PhotoFacts`, the beat grid, the
capabilities, the target runtime and the policy pack. None of those are recoverable from a
storyboard, and the API is right not to hold them. So the planner's own request is kept when the
film is first planned (`PipelineContext.plan_request`) and looked up here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pfs_api.identity import TenantScope
from pfs_api.records import JoinChoiceRecord, StoryboardEdit, StoryboardRecord
from pfs_planning import FilmPlanner
from pfs_planning.planner import JoinChoice, PlanRequest

from .storyboard import device_catalogue, storyboard_from_plan


@runtime_checkable
class PlanRequests(Protocol):
    """Where a re-plan finds the request that produced a project's film.

    A port rather than a dict so the durable version — the planner's inputs read back out of the
    project's own tables — is a swap rather than a rewrite. There is no Postgres here, so the
    implementation below is in-memory and the caller has to put something in it; that is the
    honest shape of a missing store, and it is why nothing in this module has a default for it.
    """

    def request_for(self, tenant_id: str, project_id: str) -> PlanRequest: ...


class UnknownProject(LookupError):
    """No planner inputs are on record for this project.

    Raised rather than answered with an empty `PlanRequest`: planning a film from no photos
    would return an empty storyboard, and an empty storyboard is indistinguishable from a film
    the user deleted every photo from.
    """


@dataclass
class InMemoryPlanRequests:
    """`(tenant, project) -> PlanRequest`, remembered when the film was planned.

    Populated by whoever ran the pipeline — `remember_pipeline` does it from a `Pipeline` — and
    lost with the process. What that costs is exactly and only this: after a restart, a Gate B
    edit cannot be answered until stages ①-⑦ have run again for that project. It cannot silently
    answer one wrongly, which is the property worth keeping.
    """

    requests: dict[tuple[str, str], PlanRequest] = field(default_factory=dict)

    def remember(self, tenant_id: str, project_id: str, request: PlanRequest) -> None:
        self.requests[(tenant_id, project_id)] = request

    def remember_pipeline(self, tenant_id: str, project_id: str, pipeline: Any) -> None:
        """Take the request straight off a `Pipeline`'s context.

        Fails loudly on a pipeline that has not planned yet, because the alternative is a
        project that looks registered and answers no edit.
        """
        request = pipeline.context.plan_request
        if request is None:
            raise ValueError(
                "this pipeline has not planned yet, so there is no request to remember: run "
                "stage 'story' first (build_pipeline does)"
            )
        self.remember(tenant_id, project_id, request)

    def request_for(self, tenant_id: str, project_id: str) -> PlanRequest:
        try:
            return self.requests[(tenant_id, project_id)]
        except KeyError:
            raise UnknownProject(
                f"no planner inputs on record for project {project_id!r} of tenant "
                f"{tenant_id!r}; a re-plan needs the curated photos, the beat grid and the "
                "capabilities the film was planned from, and none of those are in a storyboard"
            ) from None


def to_join_choice(record: JoinChoiceRecord) -> JoinChoice:
    """`JoinChoiceRecord` -> `JoinChoice`, field for field.

    They mirror each other on purpose, and the field that matters most is the key: **a join is
    identified by `(from_photo, to_photo)`, never by clip ordinal.** A user who reorders the
    photos shifts every ordinal, so an ordinal-keyed choice reattaches to the wrong join — the
    class of bug that produces a film that plays and is wrong.
    """
    return JoinChoice(
        from_photo=record.from_photo,
        to_photo=record.to_photo,
        device_id=record.device_id,
        acknowledged=record.acknowledged,
    )


@dataclass
class PipelineReplanner:
    """`pfs_api.repositories.Replanner`, backed by the real `FilmPlanner`.

    The three things it does either side of the planner call are the three the API asked for and
    nothing else: build the request, run the plan, project the result. Every verdict on the edit —
    an unknown photo, a repeated join, an unknown device, a rule the chosen transition breaks —
    comes from S4, because the section that owns the rule owns the objection to breaking it.
    """

    requests: PlanRequests
    planner: FilmPlanner = field(default_factory=FilmPlanner)
    #: S5's compiler, used to re-write the prose for a join whose transition changed. `None`
    #: leaves those fields empty rather than carrying a beat line describing a coat that is no
    #: longer there.
    compiler: Any = None
    #: Warnings for the device catalogue, keyed by `device_id`. Empty by default: `Device` has no
    #: `warning` field, and text composed here would be this package holding an opinion about a
    #: transition (CCR Ask 2). A caller with the text already may pass it, explicitly.
    device_warnings: dict[str, str] = field(default_factory=dict)
    replans: list[StoryboardEdit] = field(default_factory=list)
    #: `clip_id -> reason` for clips the LAST re-plan could not get prose for, replaced on every
    #: call. Today that is one case and it is a live contradiction rather than an edge: S5's
    #: `occluder_sentences` raises for PARTICLE and LIGHT, and the product says both are the
    #: user's to pick (`AC-M2-18`). The edit is honoured and the storyboard comes back with the
    #: device, the occluder and V1's objection on it — the prompt is simply absent, and this says
    #: why. `docs/ccr/s5-refuses-the-two-devices-the-product-now-allows.md`.
    prose_refusals: dict[str, str] = field(default_factory=dict)

    def replan(
        self, scope: TenantScope, current: StoryboardRecord, edit: StoryboardEdit
    ) -> StoryboardRecord:
        """Re-plan `current` with the user's order and choices applied.

        Raises `ValueError` for an edit that cannot be honoured, which is the port's contract and
        is not softened here: an omitted photo repaired by guessing vanishes from the user's film
        without anyone saying so. Those messages come from `_apply_user_order` and
        `_index_choices` inside S4 — the same text the planner would give any other caller.
        """
        if scope.tenant_id != current.tenant_id:
            # A cross-tenant re-plan would return one tenant's film to another. The port takes
            # the scope first precisely so this is checkable rather than assumed.
            raise ValueError(
                f"scope tenant {scope.tenant_id!r} does not own storyboard "
                f"{current.project_id!r} (tenant {current.tenant_id!r})"
            )
        self.replans.append(edit)
        base = self.requests.request_for(scope.tenant_id, current.project_id)
        request = base.model_copy(
            update={
                # Both fields are partial by design: an empty order means the planner's order
                # stands, and an absent join keeps its proposal, so a user who changes one
                # transition out of twenty-three does not restate the other twenty-two.
                "photo_order": tuple(edit.photo_order),
                "join_choices": tuple(to_join_choice(c) for c in edit.join_choices),
                # A pinned opener and an explicit running order are the same decision made twice,
                # and the order is the one the user just made. Left alone when they gave no order.
                "opener_photo_id": None if edit.photo_order else base.opener_photo_id,
            }
        )
        plan = self.planner.plan(request)
        self.prose_refusals = {}
        return storyboard_from_plan(
            plan,
            project_id=current.project_id,
            tenant_id=current.tenant_id,
            photos=request.photos,
            previous=current,
            devices=device_catalogue(self.device_warnings),
            compiler=self.compiler,
            policy=request.policy,
            refusals=self.prose_refusals,
        )


__all__ = [
    "InMemoryPlanRequests",
    "PipelineReplanner",
    "PlanRequests",
    "UnknownProject",
    "to_join_choice",
]
