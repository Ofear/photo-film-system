"""The `job` and `job_step` state machines (docs/03 §3).

Two things here are load-bearing and easy to lose:

1. **Transitions are a whitelist, not a convention.** `docs/03 §3` draws the diagram; this
   module is that diagram as data, and `JobStep.transition_to` refuses anything not on it.
   A hand-rolled scheduler that lets `succeeded → running` happen once will duplicate spend
   exactly once, in production, on someone's paid film.

2. **`attempt` and `billable_attempts` are different counters.** The retry budget the user
   approves at Gate B (`docs/06 §5.2`, default 2, max 3) governs generations the *vendor
   charged for*. A 402, an API error or an invalid payload costs nothing (`docs/06 §5.2`
   table), so it must not consume the budget the user paid for — otherwise three provider
   hiccups silently spend a clip's whole allowance without producing a frame.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pfs_contracts.domain.enums import TaskStatus


class IllegalTransition(RuntimeError):
    """An attempt to move a job or step somewhere the state machine does not allow."""


# --------------------------------------------------------------------------- #
# Stages
# --------------------------------------------------------------------------- #


class Stage(StrEnum):
    """The twelve pipeline stages of `docs/01 §1`, with ⑨ GENERATE split into the steps it
    actually decomposes into.

    ⑨ is split because its parts have different failure modes and different retry
    semantics: a submit can hit 402, a poll can stall for 47 minutes, a fetch can hang at
    262144 bytes with the video already sitting on the vendor's server. Collapsing them
    into one step forces a re-*generation* to recover from a download bug, which is exactly
    the mistake `docs/01 §7` warns about ("re-fetch, never regenerate").

    RESERVE/RELEASE are per-segment credit steps (`docs/06 §5.0`) and CHAIN_FRAME is the
    extraction whose edge makes the serial chain explicit (`docs/03 §3`).
    """

    INGEST = "ingest"  # ①
    UNDERSTAND = "understand"  # ②
    CURATE = "curate"  # ③
    GATE_A = "gate_a"  # ──▶ GATE A
    STORY = "story"  # ④
    BEAT_GRID = "beat_grid"  # ⑤
    ANCHORS = "anchors"  # ⑥
    TRANSITIONS = "transitions"  # ⑦
    GATE_B = "gate_b"  # ──▶ GATE B
    COMPILE = "compile"  # ⑧
    RESERVE = "reserve"  # ⑨ per-segment credit reservation
    GENERATE = "generate"  # ⑨ submit
    POLL = "poll"  # ⑨ delayed re-enqueue
    FETCH = "fetch"  # ⑨ chunked download
    QC = "qc"  # ⑩
    CHAIN_FRAME = "chain_frame"  # ⑨ extract last frame -> next clip's first_frame
    RELEASE = "release"  # ⑨ release the unspent reservation remainder
    ASSEMBLE = "assemble"  # ⑪
    DELIVER = "deliver"  # ⑫


class StageScope(StrEnum):
    """What a step's `item_key` refers to (`docs/03 §3`: asset_id / clip_id / 'film')."""

    ASSET = "asset"
    CLIP = "clip"
    SEGMENT = "segment"
    FILM = "film"


STAGE_SCOPE: dict[Stage, StageScope] = {
    Stage.INGEST: StageScope.ASSET,
    Stage.UNDERSTAND: StageScope.ASSET,
    Stage.CURATE: StageScope.FILM,
    Stage.GATE_A: StageScope.FILM,
    Stage.STORY: StageScope.FILM,
    Stage.BEAT_GRID: StageScope.FILM,
    Stage.ANCHORS: StageScope.ASSET,
    Stage.TRANSITIONS: StageScope.FILM,
    Stage.GATE_B: StageScope.FILM,
    Stage.COMPILE: StageScope.CLIP,
    Stage.RESERVE: StageScope.SEGMENT,
    Stage.GENERATE: StageScope.CLIP,
    Stage.POLL: StageScope.CLIP,
    Stage.FETCH: StageScope.CLIP,
    Stage.QC: StageScope.CLIP,
    Stage.CHAIN_FRAME: StageScope.CLIP,
    Stage.RELEASE: StageScope.SEGMENT,
    Stage.ASSEMBLE: StageScope.FILM,
    Stage.DELIVER: StageScope.FILM,
}

#: Steps that park in `awaiting_input` the moment their dependencies are met, and wait for a
#: human signal rather than a worker. Days of pause is a normal outcome, not a timeout.
GATE_STAGES: frozenset[Stage] = frozenset({Stage.GATE_A, Stage.GATE_B})

#: Stages that spend the user's money. Only these consult the reservation and write a
#: generation row.
PAID_STAGES: frozenset[Stage] = frozenset({Stage.GENERATE})


# --------------------------------------------------------------------------- #
# Step state machine
# --------------------------------------------------------------------------- #


class StepStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    RETRYING = "retrying"
    AWAITING_INPUT = "awaiting_input"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ESCALATED = "escalated"


#: `docs/03 §3` as data. Each documented edge carries the reason it exists, because the
#: non-obvious ones are the ones a later change will try to delete.
STEP_TRANSITIONS: dict[StepStatus, frozenset[StepStatus]] = {
    # deps satisfied -> ready; a gate stage parks instead; a dead dependency fails it out
    StepStatus.PENDING: frozenset(
        {StepStatus.READY, StepStatus.AWAITING_INPUT, StepStatus.FAILED}
    ),
    # PENDING again: the job paused (402) before this step was ever leased. Nothing was
    # spent and no attempt was consumed, so it must be indistinguishable from never-run.
    StepStatus.READY: frozenset({StepStatus.RUNNING, StepStatus.PENDING, StepStatus.FAILED}),
    # READY again: delayed re-enqueue. A poll is a step that sets not_before = now + 10s and
    # returns to ready (docs/03 §3) — NOT a step that blocks a worker for three minutes.
    StepStatus.RUNNING: frozenset(
        {
            StepStatus.SUCCEEDED,
            StepStatus.READY,
            StepStatus.RETRYING,
            StepStatus.FAILED,
            StepStatus.ESCALATED,
            StepStatus.PENDING,
            StepStatus.AWAITING_INPUT,
        }
    ),
    StepStatus.RETRYING: frozenset({StepStatus.READY, StepStatus.FAILED}),
    StepStatus.AWAITING_INPUT: frozenset({StepStatus.READY, StepStatus.FAILED}),
    # Terminal. There is deliberately no edge out of SUCCEEDED: a re-run is a NEW step with
    # a new key, never a resurrection of the row that already recorded a spend.
    StepStatus.SUCCEEDED: frozenset(),
    StepStatus.FAILED: frozenset({StepStatus.ESCALATED, StepStatus.RETRYING}),
    # The user picked one of the two suggested alternatives (docs/04 §5) -> back in the run.
    StepStatus.ESCALATED: frozenset({StepStatus.READY}),
}

TERMINAL_STEP_STATUSES: frozenset[StepStatus] = frozenset(
    {StepStatus.SUCCEEDED, StepStatus.FAILED, StepStatus.ESCALATED}
)


class JobStep(BaseModel):
    """One unit of work, retry and idempotency (`docs/03 §3`).

    Mutable on purpose: this is operational state, unlike every type in `pfs_contracts`,
    which is immutable data. The repository stores and returns copies so a worker holding a
    stale object cannot silently write through to the store — which is what makes the
    kill-the-worker test mean anything.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    job_id: str
    stage: Stage
    item_key: str
    status: StepStatus = StepStatus.PENDING
    attempt: int = 0
    #: Generations the vendor charged for. Governed by the Gate B retry budget; see module
    #: docstring for why this is not `attempt`.
    billable_attempts: int = 0
    max_attempts: int = 3
    input_hash: str = ""
    output_ref: str | None = None
    depends_on: tuple[str, ...] = ()
    not_before: float = 0.0
    updated_at: float = 0.0
    error: dict[str, Any] | None = None

    # --- leasing: what stops two workers running one step ------------------- #
    lease_owner: str | None = None
    lease_expires_at: float = 0.0

    # --- external task tracking: what makes a stall detectable -------------- #
    external_task_id: str | None = None
    #: The provider's own `submitted_at`, kept verbatim so a `TaskRef` can be rebuilt after a
    #: restart. Contracts never generate a timestamp (`TaskRef.submitted_at`), so losing this
    #: would mean losing the ability to poll a task we already paid for.
    external_submitted_at: str | None = None
    external_status: TaskStatus | None = None
    external_updated_at: str | None = None
    #: When `external_updated_at` last CHANGED, on our clock. A stall is measured from here,
    #: never from `submitted_at` — a task that progresses for 20 minutes then freezes for 10
    #: is stalled, and a threshold measured from submission would miss it.
    external_unchanged_since: float = 0.0

    # --- idempotency / repair ---------------------------------------------- #
    #: Rule ids repaired on this step so far, in order. Feeds `mutation_token`, which is what
    #: keeps a repaired retry from hitting the cache of the take it is trying to replace.
    repairs: tuple[str, ...] = ()
    #: A duplicate generation caused by OUR stall race on an uncancellable task. The vendor
    #: bills us; the user is not billed (`CLAUDE.md` rule 7, `docs/06 §5.2`).
    absorbed: bool = False
    #: Resubmissions of the external task that did NOT consume the user's retry budget: a
    #: provider-side failure and a stall race both produce a new task for the same paid
    #: attempt (`docs/06 §5.2` — the vendor charges for neither). Capped separately from
    #: `billable_attempts` so three provider hiccups cannot silently spend a clip's whole
    #: allowance without producing a frame.
    resubmissions: int = 0
    #: Set immediately BEFORE submit(), cleared once a TaskRef is persisted. A step found
    #: RUNNING with this set and no `external_task_id` crashed inside the submit window and
    #: may have spent money we have no reference for — see `scheduler.recover`.
    submit_intent: str | None = None

    notes: list[str] = Field(default_factory=list)

    # ------------------------------------------------------------------ #

    def can_transition_to(self, target: StepStatus) -> bool:
        return target in STEP_TRANSITIONS[self.status]

    def transition_to(self, target: StepStatus, *, now: float) -> None:
        if not self.can_transition_to(target):
            raise IllegalTransition(
                f"step {self.id} ({self.stage.value}/{self.item_key}): "
                f"{self.status.value} -> {target.value} is not a legal transition"
            )
        self.status = target
        self.updated_at = now

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STEP_STATUSES

    @property
    def retries_exhausted(self) -> bool:
        return self.attempt >= self.max_attempts

    def lease_held_at(self, now: float) -> bool:
        return self.lease_owner is not None and self.lease_expires_at > now

    def observe_external(self, status: TaskStatus, updated_at: str, *, now: float) -> bool:
        """Record a poll result. Returns True if the provider reported forward progress.

        Progress is defined as a CHANGE in `updated_at_external`, not as a status or a
        progress percentage: the 47-minute reference task reported `running` the whole time
        and never moved its timestamp, and that frozen field was the only available signal
        (`pfs_contracts.domain.values.TaskState`).
        """
        moved = updated_at != self.external_updated_at
        self.external_status = status
        self.external_updated_at = updated_at
        if moved:
            self.external_unchanged_since = now
        return moved

    def stalled_for(self, now: float) -> float:
        return max(0.0, now - self.external_unchanged_since)


# --------------------------------------------------------------------------- #
# Job state machine
# --------------------------------------------------------------------------- #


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


class PauseReason(StrEnum):
    BALANCE = "balance"
    PROVIDER_OUTAGE = "provider_outage"


_ABORTS: frozenset[JobStatus] = frozenset({JobStatus.FAILED, JobStatus.CANCELLED})

JOB_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.CREATED: frozenset({JobStatus.PLANNING}) | _ABORTS,
    # planning runs twice: once to reach Gate A, once more to reach Gate B (docs/03 §3)
    JobStatus.PLANNING: frozenset(
        {JobStatus.AWAITING_GATE_A, JobStatus.AWAITING_GATE_B, JobStatus.PAUSED}
    )
    | _ABORTS,
    JobStatus.AWAITING_GATE_A: frozenset({JobStatus.PLANNING}) | _ABORTS,
    JobStatus.AWAITING_GATE_B: frozenset({JobStatus.GENERATING, JobStatus.PLANNING}) | _ABORTS,
    JobStatus.GENERATING: frozenset({JobStatus.ASSEMBLING, JobStatus.PAUSED}) | _ABORTS,
    JobStatus.ASSEMBLING: frozenset({JobStatus.DELIVERING, JobStatus.PAUSED}) | _ABORTS,
    JobStatus.DELIVERING: frozenset({JobStatus.COMPLETE, JobStatus.PAUSED}) | _ABORTS,
    # A pause is never a dead end. Resume returns to whatever phase was interrupted, with
    # every completed step still succeeded — that is the entire point of step-level state.
    JobStatus.PAUSED: frozenset(
        {
            JobStatus.PLANNING,
            JobStatus.GENERATING,
            JobStatus.ASSEMBLING,
            JobStatus.DELIVERING,
        }
    )
    | _ABORTS,
    JobStatus.COMPLETE: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tenant_id: str
    status: JobStatus = JobStatus.CREATED
    #: The phase to return to on resume. Captured on pause so a 402 mid-generation does not
    #: have to be reconstructed by inspecting every step.
    resume_to: JobStatus | None = None
    pause_reason: PauseReason | None = None
    pause_detail: str = ""
    updated_at: float = 0.0

    def can_transition_to(self, target: JobStatus) -> bool:
        return target in JOB_TRANSITIONS[self.status]

    def transition_to(self, target: JobStatus, *, now: float) -> None:
        if not self.can_transition_to(target):
            raise IllegalTransition(
                f"job {self.id}: {self.status.value} -> {target.value} is not a legal transition"
            )
        self.status = target
        self.updated_at = now

    def pause(self, reason: PauseReason, detail: str, *, now: float) -> None:
        self.resume_to = self.status
        self.pause_reason = reason
        self.pause_detail = detail
        self.transition_to(JobStatus.PAUSED, now=now)

    def resume(self, *, now: float) -> None:
        if self.status is not JobStatus.PAUSED:
            raise IllegalTransition(f"job {self.id} is {self.status.value}, not paused")
        target = self.resume_to or JobStatus.GENERATING
        self.transition_to(target, now=now)
        self.resume_to = None
        self.pause_reason = None
        self.pause_detail = ""


__all__ = [
    "GATE_STAGES",
    "JOB_TRANSITIONS",
    "PAID_STAGES",
    "STAGE_SCOPE",
    "STEP_TRANSITIONS",
    "TERMINAL_STEP_STATUSES",
    "IllegalTransition",
    "Job",
    "JobStatus",
    "JobStep",
    "PauseReason",
    "Stage",
    "StageScope",
    "StepStatus",
]
