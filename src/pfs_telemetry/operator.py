"""Operator UI — the job step DAG, per-clip drill-down, actions and replay.

`docs/07 §4`: because a job runs for an hour across dozens of steps, an internal operator view
is not optional, and **the rendered step DAG is the single most useful debugging surface in the
system**.

What this module is: the view models and the renderers. What it is not: HTML. S10 owns the web
app, so the deliverable here is a JSON payload S10 can render, plus two renderers that work
with no front end at all — `render_ascii()` for a terminal and `to_dot()` for Graphviz. That
ordering is deliberate: an operator surface that only exists once the React app ships is
unavailable exactly during the early incidents it was built for.

The DAG is derived from `job_step` (`docs/03 §3`), which is the **source of truth for workflow
state, not a log** — a stuck job is answered with SQL, so this module reads rows and never
reconstructs state from spans. Traces answer "why was it slow"; `job_step` answers "where is
it".
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Iterable, Sequence


class StepStatus(StrEnum):
    """`docs/03 §3`. `awaiting_input` is a *healthy* state that can last days."""

    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    RETRYING = "retrying"
    AWAITING_INPUT = "awaiting_input"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ESCALATED = "escalated"


class JobStatus(StrEnum):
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


#: Statuses that are waiting on work rather than on a human. Only these count toward the
#: staleness that queue starvation measures — including `awaiting_input` would fire the
#: starvation alert on every job whose user went home for the weekend.
ACTIVE_WAITING: Final[frozenset[StepStatus]] = frozenset(
    {StepStatus.READY, StepStatus.RUNNING, StepStatus.RETRYING}
)


class StepNode(BaseModel):
    """One `job_step` row as the operator sees it.

    `trace_id` is carried so the DAG links to the trace. Without it an operator finds the
    stuck step here and then has to guess a time range in the tracing backend, which is where
    the debugging session actually stalls.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    stage: str
    item_key: str
    status: StepStatus
    attempt: int = 0
    max_attempts: int = 3
    input_hash: str | None = None
    output_ref: str | None = None
    depends_on: tuple[str, ...] = ()
    age_s: float = 0.0
    duration_s: float | None = None
    not_before_s: float | None = None
    error: dict[str, Any] | None = None
    trace_id: str | None = None
    cost_usd: float = 0.0

    @property
    def is_terminal(self) -> bool:
        return self.status in {StepStatus.SUCCEEDED, StepStatus.FAILED, StepStatus.ESCALATED}

    @property
    def retries_exhausted(self) -> bool:
        return self.attempt >= self.max_attempts and self.status is StepStatus.FAILED


class JobSummary(BaseModel):
    """A row in the operator's job list (`docs/07 §4`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    tenant_id: str
    project_id: str
    status: JobStatus
    age_s: float
    spend_so_far_usd: float = 0.0
    credits_reserved: float = 0.0
    stalled: bool = False
    stalled_reason: str = ""
    steps_total: int = 0
    steps_succeeded: int = 0

    @property
    def progress(self) -> float:
        if not self.steps_total:
            return 0.0
        return self.steps_succeeded / self.steps_total


class CycleError(ValueError):
    """`depends_on` contains a cycle.

    Surfaced rather than silently ignored: the chain edge in `docs/03 §3` (clip N+1 depends on
    clip N's chain-frame extraction) is exactly the kind of edge a planner bug turns into a
    self-dependency, and the symptom is a job that never progresses with no failing step to
    look at — i.e. it looks identical to queue starvation but is not.
    """


class JobDag(BaseModel):
    """The step DAG for one job, with layering computed once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    steps: tuple[StepNode, ...]
    stall_threshold_s: float = 15 * 60

    def by_id(self) -> dict[str, StepNode]:
        return {step.id: step for step in self.steps}

    def layers(self) -> tuple[tuple[StepNode, ...], ...]:
        """Kahn layering: each layer is what could run in parallel once the previous is done.

        This is what makes the rendered DAG readable — the 23-clip film's serial chain becomes
        23 layers, and a genuinely parallel 4-segment plan becomes 4 wide ones. A flat list of
        steps hides exactly the property being debugged.
        """
        nodes = self.by_id()
        remaining = {
            step_id: {dep for dep in step.depends_on if dep in nodes}
            for step_id, step in nodes.items()
        }
        layers: list[tuple[StepNode, ...]] = []
        while remaining:
            ready = sorted(sid for sid, deps in remaining.items() if not deps)
            if not ready:
                raise CycleError(
                    f"job {self.job_id}: depends_on contains a cycle among "
                    f"{sorted(remaining)} — the job can never progress"
                )
            layers.append(tuple(nodes[sid] for sid in ready))
            for sid in ready:
                del remaining[sid]
            for deps in remaining.values():
                deps.difference_update(ready)
        return tuple(layers)

    def blocked_steps(self) -> tuple[StepNode, ...]:
        """Steps waiting on work for longer than the stall threshold.

        The operator equivalent of the `queue_starvation` alert, scoped to one job: the alert
        says the platform has a problem, this says which step to look at.
        """
        return tuple(
            step
            for step in self.steps
            if step.status in ACTIVE_WAITING and step.age_s > self.stall_threshold_s
        )

    def critical_path(self) -> tuple[StepNode, ...]:
        """Longest dependency chain by duration — "which stage dominates wall-clock"
        (`docs/07 §6`), answered per job instead of in aggregate.

        Ties break toward the **longer** chain. On a job that is still running the unfinished
        tail has no duration yet, so a pure-duration comparison stops the path just before the
        step the operator is actually looking for.
        """
        nodes = self.by_id()
        best: dict[str, tuple[float, tuple[str, ...]]] = {}

        def rank(item: tuple[float, tuple[str, ...]]) -> tuple[float, int]:
            return item[0], len(item[1])

        for layer in self.layers():
            for step in layer:
                own = step.duration_s or 0.0
                candidates = [best[dep] for dep in step.depends_on if dep in best]
                if candidates:
                    cost, path = max(candidates, key=rank)
                else:
                    cost, path = 0.0, ()
                best[step.id] = (cost + own, (*path, step.id))

        if not best:
            return ()
        _, path = max(best.values(), key=rank)
        return tuple(nodes[sid] for sid in path)

    def summary_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for step in self.steps:
            counts[step.status.value] = counts.get(step.status.value, 0) + 1
        return counts


# -- renderers ---------------------------------------------------------------- #

_STATUS_GLYPH: Final[dict[StepStatus, str]] = {
    StepStatus.PENDING: "·",
    StepStatus.READY: "o",
    StepStatus.RUNNING: ">",
    StepStatus.RETRYING: "~",
    StepStatus.AWAITING_INPUT: "?",
    StepStatus.SUCCEEDED: "+",
    StepStatus.FAILED: "x",
    StepStatus.ESCALATED: "!",
}


def render_ascii(dag: JobDag) -> str:
    """The DAG as text, one layer per block.

    ASCII rather than only JSON because the first person to need this surface is whoever is
    debugging a stuck job from a shell, before any UI exists. Glyphs are single characters so a
    23-clip job fits on a screen.
    """
    lines = [f"job {dag.job_id}"]
    for index, layer in enumerate(dag.layers()):
        lines.append(f"  layer {index}")
        for step in layer:
            glyph = _STATUS_GLYPH[step.status]
            detail = [f"attempt {step.attempt}/{step.max_attempts}"]
            if step.duration_s is not None:
                detail.append(f"{step.duration_s:.1f}s")
            if step.status in ACTIVE_WAITING and step.age_s > dag.stall_threshold_s:
                detail.append(f"STALLED {step.age_s / 60:.0f}m")
            if step.error:
                detail.append(f"error={step.error.get('failure_kind', 'unknown')}")
            lines.append(
                f"    {glyph} {step.stage:<10} {step.item_key:<14} " + "  ".join(detail)
            )
    return "\n".join(lines)


def to_dot(dag: JobDag) -> str:
    """Graphviz source. Failed and stalled steps are filled, so the eye lands on them."""
    lines = [
        f'digraph "job_{dag.job_id}" {{',
        "  rankdir=LR;",
        '  node [shape=box, style=rounded];',
    ]
    blocked = {step.id for step in dag.blocked_steps()}
    for step in dag.steps:
        if step.status in {StepStatus.FAILED, StepStatus.ESCALATED}:
            style = ', style="rounded,filled", fillcolor="#f8d7da"'
        elif step.id in blocked:
            style = ', style="rounded,filled", fillcolor="#fff3cd"'
        elif step.status is StepStatus.SUCCEEDED:
            style = ', style="rounded,filled", fillcolor="#d4edda"'
        else:
            style = ""
        label = f"{step.stage}\\n{step.item_key}\\n{step.status.value}"
        lines.append(f'  "{step.id}" [label="{label}"{style}];')
    for step in dag.steps:
        for dep in step.depends_on:
            lines.append(f'  "{dep}" -> "{step.id}";')
    lines.append("}")
    return "\n".join(lines)


def to_json(dag: JobDag) -> dict[str, Any]:
    """The payload S10 renders. Layers are precomputed here so the front end never has to
    implement a topological sort — two implementations of the DAG layout is two bugs."""
    return {
        "job_id": dag.job_id,
        "counts": dag.summary_counts(),
        "blocked": [step.id for step in dag.blocked_steps()],
        "critical_path": [step.id for step in dag.critical_path()],
        "layers": [
            [step.model_dump(mode="json") for step in layer] for layer in dag.layers()
        ],
    }


# -- per-clip drill-down ------------------------------------------------------ #


class SpecVersion(BaseModel):
    """One `transition_spec` version with its provenance.

    `created_by` carries `planner` | `repair:<rule>` | `user`, and it is the field that makes
    this view worth building: the question at 2am is not "what is the prompt" but "which of the
    six revisions is running, and who made it".
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int
    created_by: str
    device_family: str
    device_id: str = ""
    compiler_id: str = ""
    compiler_version: str = ""
    created_at: str = ""


class GenerationAttempt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attempt: int
    generation_id: str
    spec_version: int
    model_id: str
    status: str
    external_task_id: str | None = None
    cost_usd: float = 0.0
    billable: bool = False
    failure_kind: str | None = None
    qc_verdict: str | None = None
    qc_severity_max: str | None = None
    qc_metrics: dict[str, float] = Field(default_factory=dict)
    contact_sheet_key: str | None = None
    trace_id: str | None = None


class ClipDrilldown(BaseModel):
    """Everything known about one clip. `docs/07 §4`, per-clip drill-down.

    Carries no prompt text. The operator view is a debugging surface with broad internal
    access; prompts are personal data (`docs/05 §4`), so the prompt is fetched from
    `transition_spec` by whoever has the right to see it, keyed on `spec_version`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    clip_id: str
    ordinal: int
    status: str
    spec_versions: tuple[SpecVersion, ...] = ()
    attempts: tuple[GenerationAttempt, ...] = ()

    @property
    def total_cost_usd(self) -> float:
        return sum(a.cost_usd for a in self.attempts)

    @property
    def billable_attempts(self) -> int:
        return sum(1 for a in self.attempts if a.billable)

    @property
    def repair_rules_tried(self) -> tuple[str, ...]:
        return tuple(
            v.created_by.removeprefix("repair:")
            for v in self.spec_versions
            if v.created_by.startswith("repair:")
        )


# -- actions ------------------------------------------------------------------ #


class OperatorAction(StrEnum):
    """`docs/07 §4`, actions. Every one of these spends money, changes what a user receives,
    or both — which is why `ActionRequest` demands an actor and a reason."""

    RETRY_STEP = "retry_step"
    SKIP_STEP = "skip_step"
    FORCE_ACCEPT_CLIP = "force_accept_clip"
    PAUSE_JOB = "pause_job"
    RESUME_JOB = "resume_job"
    REFUND_CREDITS = "refund_credits"
    RESUBMIT_EXTERNAL_TASK = "resubmit_external_task"


#: Actions that cause model spend. The UI must show a cost estimate before these, because
#: attempt-based billing means an operator retry is a charge (`CLAUDE.md` rule 7).
SPENDING_ACTIONS: Final[frozenset[OperatorAction]] = frozenset(
    {
        OperatorAction.RETRY_STEP,
        OperatorAction.RESUBMIT_EXTERNAL_TASK,
    }
)


class ActionRequest(BaseModel):
    """An operator action, as an audited request.

    `actor` and `reason` are required, not optional. Force-accepting a clip overrides the QC
    engine and refunding credits moves money; an unattributed action of either kind is
    indefensible three months later, and both are exactly the kind of thing done in a hurry.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: OperatorAction
    job_id: str
    actor: str
    reason: str
    step_id: str | None = None
    clip_id: str | None = None
    credits: float | None = None

    def model_post_init(self, _context: object) -> None:
        if not self.actor.strip() or not self.reason.strip():
            raise ValueError("operator actions require a non-empty actor and reason")
        needs_step = {
            OperatorAction.RETRY_STEP,
            OperatorAction.SKIP_STEP,
            OperatorAction.RESUBMIT_EXTERNAL_TASK,
        }
        if self.action in needs_step and not self.step_id:
            raise ValueError(f"{self.action.value} requires step_id")
        if self.action is OperatorAction.FORCE_ACCEPT_CLIP and not self.clip_id:
            raise ValueError("force_accept_clip requires clip_id")
        if self.action is OperatorAction.REFUND_CREDITS and self.credits is None:
            raise ValueError("refund_credits requires credits")

    @property
    def will_spend(self) -> bool:
        return self.action in SPENDING_ACTIONS


class ActionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action: OperatorAction
    accepted: bool
    detail: str = ""
    estimated_cost_usd: float = 0.0


@runtime_checkable
class OperatorBackend(Protocol):
    """What the operator UI needs from the rest of the system.

    A protocol so this package depends on no other section (`docs/08 §2`): S6 implements the
    step reads and the actions, S9 exposes them over HTTP. S12 owns the *shape* of the surface
    and its renderers.
    """

    def list_jobs(self, *, stalled_only: bool = False) -> Sequence[JobSummary]: ...
    def job_dag(self, job_id: str) -> JobDag: ...
    def clip_drilldown(self, clip_id: str) -> ClipDrilldown: ...
    def apply(self, request: ActionRequest) -> ActionResult: ...


class InMemoryOperatorBackend:
    """Reference backend. Records applied actions so a test can assert the audit trail exists,
    and refuses an action against an unknown job rather than silently succeeding."""

    def __init__(
        self,
        jobs: Iterable[JobSummary] = (),
        dags: Iterable[JobDag] = (),
        clips: Iterable[ClipDrilldown] = (),
    ) -> None:
        self._jobs = {job.job_id: job for job in jobs}
        self._dags = {dag.job_id: dag for dag in dags}
        self._clips = {clip.clip_id: clip for clip in clips}
        self.applied: list[ActionRequest] = []

    def list_jobs(self, *, stalled_only: bool = False) -> Sequence[JobSummary]:
        jobs = sorted(self._jobs.values(), key=lambda j: j.age_s, reverse=True)
        return tuple(j for j in jobs if j.stalled) if stalled_only else tuple(jobs)

    def job_dag(self, job_id: str) -> JobDag:
        return self._dags[job_id]

    def clip_drilldown(self, clip_id: str) -> ClipDrilldown:
        return self._clips[clip_id]

    def apply(self, request: ActionRequest) -> ActionResult:
        if request.job_id not in self._jobs:
            return ActionResult(
                action=request.action, accepted=False, detail=f"unknown job {request.job_id}"
            )
        self.applied.append(request)
        return ActionResult(action=request.action, accepted=True, detail="applied")


# -- replay ------------------------------------------------------------------- #


class ReplayPlan(BaseModel):
    """What re-running a job from stage N would do (`docs/07 §4`, replay).

    Replay is what makes tuning the QC engine or a compiler affordable: everything before the
    replay point is served from the idempotency cache (`docs/01 §5`) and costs nothing, so only
    the changed tail is re-generated. The plan is computed and shown *before* execution because
    the tail is a real charge, and "replay from analysis" on a 23-clip film is the whole film's
    spend again.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    from_stage: str
    reused_step_ids: tuple[str, ...]
    rerun_step_ids: tuple[str, ...]
    estimated_spend_usd: float

    @property
    def is_free(self) -> bool:
        return self.estimated_spend_usd == 0.0


def plan_replay(
    dag: JobDag,
    *,
    from_stage: str,
    stage_order: Sequence[str],
    cost_per_rerun_usd: float = 0.0,
) -> ReplayPlan:
    """Split the DAG into cache-served and re-run steps.

    `stage_order` is passed in rather than imported from an orchestration module — S12 must not
    depend on another section, and the pipeline's stage order is S6's to define. The
    `attributes.STAGES` tuple is the sensible default for a caller that has no opinion.

    A step is re-run if its own stage is at or after `from_stage`. Downstream steps of a re-run
    step are re-run too: their `input_hash` changes when their input does, so the idempotency
    cache would miss anyway — pretending otherwise would produce a plan that under-quotes the
    spend, which is the one direction a cost estimate must never be wrong in.
    """
    if from_stage not in stage_order:
        raise ValueError(f"{from_stage!r} is not in the supplied stage order")
    cutoff = stage_order.index(from_stage)

    rerun: set[str] = {
        step.id
        for step in dag.steps
        if step.stage in stage_order and stage_order.index(step.stage) >= cutoff
    }
    # Propagate downstream, layer by layer, so a step whose ancestor is re-run is re-run.
    for layer in dag.layers():
        for step in layer:
            if any(dep in rerun for dep in step.depends_on):
                rerun.add(step.id)

    reused = tuple(sorted(step.id for step in dag.steps if step.id not in rerun))
    rerun_ids = tuple(sorted(rerun))
    return ReplayPlan(
        job_id=dag.job_id,
        from_stage=from_stage,
        reused_step_ids=reused,
        rerun_step_ids=rerun_ids,
        estimated_spend_usd=len(rerun_ids) * cost_per_rerun_usd,
    )


__all__ = [
    "ACTIVE_WAITING",
    "SPENDING_ACTIONS",
    "ActionRequest",
    "ActionResult",
    "ClipDrilldown",
    "CycleError",
    "GenerationAttempt",
    "InMemoryOperatorBackend",
    "JobDag",
    "JobStatus",
    "JobSummary",
    "OperatorAction",
    "OperatorBackend",
    "ReplayPlan",
    "SpecVersion",
    "StepNode",
    "StepStatus",
    "plan_replay",
    "render_ascii",
    "to_dot",
    "to_json",
]
