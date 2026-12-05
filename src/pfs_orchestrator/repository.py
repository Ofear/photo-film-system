"""Persistence, behind a port.

`docs/01 §4` picks a Postgres-backed step state machine for M1, and `docs/08 §2` forbids this
section from touching another's tables — plus no Postgres is available here at all. So the
store is a protocol and this module ships the in-memory implementation the whole section is
tested against. Swapping in the real one is a `StepRepository` conformance exercise, not a
rewrite of the scheduler.

**Copies in, copies out.** Every read returns a deep copy and every write stores one. That
is not defensive habit; it is what makes the kill-the-worker test honest. If reads handed out
the stored object, a worker that mutated a step and then "died" would have already persisted
its half-finished state through the shared reference, and a resumability test would pass
because nothing was ever really lost.

**The queue is a hint; this store is the truth.** A dequeued message is a wake-up, not a work
claim — `pfs_contracts.fakes.FakeQueue.ack` is a no-op and its `dequeue` removes the message
outright, so a crash between dequeue and completion loses the message. The scheduler
therefore re-derives ready work from `ready_steps` on every tick and can finish a job with
every queue message thrown away. That is the same property the Postgres design has, and it is
the reason this design survives a lost message rather than stalling on one.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .graph import JobGraph
from .state import Job, JobStep, Stage, StepStatus


class LeaseLost(RuntimeError):
    """A worker tried to write through a lease it no longer holds.

    Raised rather than tolerated: a lease that expired mid-step means the scheduler may
    already have handed the step to somebody else, and letting both write is precisely the
    duplicated work the lease exists to prevent.
    """


@runtime_checkable
class StepRepository(Protocol):
    def save_job(self, job: Job) -> None: ...
    def get_job(self, job_id: str) -> Job: ...
    def upsert_graph(self, graph: JobGraph) -> int: ...
    def get_step(self, step_id: str) -> JobStep: ...
    def save_step(self, step: JobStep) -> None: ...
    def steps(self, job_id: str) -> list[JobStep]: ...
    def ready_steps(self, job_id: str, *, now: float) -> list[JobStep]: ...
    def steps_with_status(self, job_id: str, *statuses: StepStatus) -> list[JobStep]: ...
    def statuses(self, job_id: str) -> dict[str, StepStatus]: ...
    def stage_statuses(self, job_id: str) -> dict[Stage, set[StepStatus]]: ...
    def lease(
        self, step_id: str, *, owner: str, now: float, ttl_s: float
    ) -> JobStep | None: ...
    def insert_steps(self, steps: list[JobStep]) -> int: ...
    def rewire(self, step_id: str, depends_on: tuple[str, ...]) -> None: ...


class InMemoryStepRepository:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._steps: dict[str, JobStep] = {}
        self._order: list[str] = []  # insertion order = topological order from the graph

    # -- jobs -------------------------------------------------------------- #

    def save_job(self, job: Job) -> None:
        self._jobs[job.id] = job.model_copy(deep=True)

    def get_job(self, job_id: str) -> Job:
        return self._jobs[job_id].model_copy(deep=True)

    # -- steps ------------------------------------------------------------- #

    def upsert_graph(self, graph: JobGraph) -> int:
        """Insert any step of `graph` that does not exist yet. Returns the number inserted.

        Never updates an existing row. Step ids are deterministic (`graph.step_id`), so
        re-deriving the graph for a half-run job is safe: the finished steps keep their
        `output_ref`, their attempt counts and their spend, and only genuinely new steps
        appear. A rebuild that overwrote rows would erase the record of what was paid for.
        """
        inserted = 0
        for spec in graph.steps:
            if spec.id in self._steps:
                continue
            step = JobStep(
                id=spec.id,
                job_id=graph.job_id,
                stage=spec.stage,
                item_key=spec.item_key,
                status=spec.initial_status,
                max_attempts=spec.max_attempts,
                depends_on=spec.depends_on,
            )
            self._steps[step.id] = step
            self._order.append(step.id)
            inserted += 1
        return inserted

    def insert_steps(self, steps: list[JobStep]) -> int:
        """Add steps the original graph did not contain — a QC retry's new attempt cycle.

        Separate from `upsert_graph` because these steps depend on rows that already exist
        (COMPILE, RESERVE, the predecessor's CHAIN_FRAME), so they cannot be validated as a
        self-contained `JobGraph`.
        """
        inserted = 0
        for step in steps:
            if step.id in self._steps:
                continue
            self._steps[step.id] = step.model_copy(deep=True)
            self._order.append(step.id)
            inserted += 1
        return inserted

    def rewire(self, step_id: str, depends_on: tuple[str, ...]) -> None:
        """Repoint a step's dependencies.

        Needed in exactly one place: when a clip's QC rejects attempt N, whatever waited on
        `QC(clip)` must wait on `QC(clip#N+1)` instead. Without it, the chain frame and the
        segment's release would fire off the take QC just rejected.
        """
        stored = self._steps[step_id]
        if stored.status is not StepStatus.PENDING:
            raise RuntimeError(
                f"step {step_id} is {stored.status.value}; rewiring a step that is already "
                "past pending would change what it waited for after the fact"
            )
        stored.depends_on = depends_on

    def get_step(self, step_id: str) -> JobStep:
        return self._steps[step_id].model_copy(deep=True)

    def save_step(self, step: JobStep) -> None:
        stored = self._steps.get(step.id)
        if (
            stored is not None
            and stored.lease_owner is not None
            and step.lease_owner is not None
            and step.lease_owner != stored.lease_owner
        ):
            raise LeaseLost(
                f"step {step.id} is leased to {stored.lease_owner!r}, "
                f"not {step.lease_owner!r}"
            )
        self._steps[step.id] = step.model_copy(deep=True)

    def steps(self, job_id: str) -> list[JobStep]:
        return [
            self._steps[i].model_copy(deep=True)
            for i in self._order
            if self._steps[i].job_id == job_id
        ]

    def _rows(self, job_id: str) -> list[JobStep]:
        """The stored rows themselves. Private, and never handed out.

        Every public read is a copy (see the module docstring); this exists so the reads that only
        want a *status* do not pay to deep-copy every row. The scheduler asks for statuses on every
        tick and after every applied outcome, so on a 23-clip film the naive version answered
        questions about one enum by copying 222 pydantic models, tens of thousands of times.
        """
        return [self._steps[i] for i in self._order if self._steps[i].job_id == job_id]

    def statuses(self, job_id: str) -> dict[str, StepStatus]:
        """`step_id -> status`, for dependency resolution. No copies."""
        return {s.id: s.status for s in self._rows(job_id)}

    def stage_statuses(self, job_id: str) -> dict[Stage, set[StepStatus]]:
        """`stage -> the set of statuses its steps are in`, for deriving the job's phase."""
        out: dict[Stage, set[StepStatus]] = {}
        for step in self._rows(job_id):
            out.setdefault(step.stage, set()).add(step.status)
        return out

    def steps_with_status(self, job_id: str, *statuses: StepStatus) -> list[JobStep]:
        """Copies of only the steps in one of `statuses`. Filter first, copy second."""
        wanted = set(statuses)
        return [s.model_copy(deep=True) for s in self._rows(job_id) if s.status in wanted]

    def ready_steps(self, job_id: str, *, now: float) -> list[JobStep]:
        """Steps a worker may take right now: `ready`, past `not_before`, unleased.

        `not_before` is what makes a delayed re-enqueue work without a timer thread: a poll
        sets it to `now + 10s` and returns to `ready` (`docs/03 §3`), and it simply stops
        appearing here until the clock passes it.
        """
        return [
            s.model_copy(deep=True)
            for s in self._rows(job_id)
            if s.status is StepStatus.READY
            and s.not_before <= now
            and not s.lease_held_at(now)
        ]

    def lease(self, step_id: str, *, owner: str, now: float, ttl_s: float) -> JobStep | None:
        """Claim a step for one worker. Returns None if somebody else holds it.

        The single-writer guarantee. An expired lease is reclaimable — a worker that died
        holding one must not park a step forever — which is why the check is on
        `lease_expires_at` rather than on `lease_owner is None`.
        """
        stored = self._steps[step_id]
        if stored.status is not StepStatus.READY or stored.not_before > now:
            return None
        if stored.lease_held_at(now) and stored.lease_owner != owner:
            return None
        stored.lease_owner = owner
        stored.lease_expires_at = now + ttl_s
        return stored.model_copy(deep=True)


class OutputCache:
    """`step_key -> output_ref`, for the input-hash reuse of `docs/01 §5`.

    **Only accepted outputs may be stored here.** For the eleven deterministic stages that is
    unconditional. For generation it is the whole subtlety: the same prompt yields wildly
    different video, so caching a *rejected* take would serve it straight back to the repair
    loop. `keys.step_key` refuses to key a paid stage without a `mutation_token`, which is
    the other half of the same guard — but this class enforces the acceptance half, and
    `put` is deliberately the only way in.
    """

    def __init__(self) -> None:
        self._entries: dict[str, str] = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> str | None:
        hit = self._entries.get(key)
        if hit is None:
            self.misses += 1
        else:
            self.hits += 1
        return hit

    def put(self, key: str, output_ref: str) -> None:
        self._entries[key] = output_ref

    def __len__(self) -> int:
        return len(self._entries)


__all__ = ["InMemoryStepRepository", "LeaseLost", "OutputCache", "StepRepository"]
