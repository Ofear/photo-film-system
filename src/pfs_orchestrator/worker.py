"""Workers, and a deterministic runner for driving a whole film.

A worker does three things: lease a ready step, run its handler, apply the outcome. It holds no
state between steps, which is what lets `crash()` be an honest simulation of death — everything
that mattered is already in the repository, and the only thing lost is a lease that the next
tick reclaims.

`Runner` executes in **waves**: one tick, then every step that tick made leasable, then the next
tick. Waves exist for a specific reason beyond convenience — they make concurrency *observable*
in a single-threaded test. Two steps in the same wave were co-schedulable; two steps in different
waves were not. That is how "clips serialize within a segment and segments run in parallel"
(`docs/01 §2`) gets proven rather than asserted: the four segment heads land in one wave, and no
two generations from the same segment ever share one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .handlers import Disposition, StepOutcome, failure_kind_of, handler_for
from .queues import Topic, topic_for
from .runtime import Runtime
from .scheduler import Scheduler
from .state import GATE_STAGES, JobStatus, JobStep, StepStatus


class Worker:
    def __init__(self, rt: Runtime, scheduler: Scheduler, name: str = "worker-1") -> None:
        self.rt = rt
        self.scheduler = scheduler
        self.name = name
        self.executed: list[str] = []

    def lease(self, step_id: str) -> JobStep | None:
        rt = self.rt
        leased = rt.repo.lease(step_id, owner=self.name, now=rt.now(), ttl_s=rt.lease_ttl_s)
        if leased is None:
            return None
        leased.transition_to(StepStatus.RUNNING, now=rt.now())
        leased.attempt = max(leased.attempt, 1)
        rt.repo.save_step(leased)
        self._consume_hint(leased)
        return leased

    def _consume_hint(self, step: JobStep) -> None:
        """Take one wake-up message off the step's topic.

        The lease is the work claim, so this changes nothing about correctness — but it is what
        keeps `Queue.oldest_ready_age_s` honest. Hints that are published and never consumed pile
        up until every topic looks starved, and a starvation alert that fires during a healthy run
        is one somebody mutes.
        """
        topic = topic_for(step.stage).value
        taken = self.rt.queue.dequeue(topic)
        if taken is not None:
            self.rt.queue.ack(taken[0])

    def run_step(self, step: JobStep) -> JobStep:
        """Run one leased step's handler and apply the result.

        An unexpected exception becomes a RETRY rather than propagating. A handler that raises is
        a bug or a transient, and either way the step's own retry budget and escalation path are
        the right response — an exception escaping to the process would take every other in-flight
        step's lease down with it.
        """
        try:
            outcome = handler_for(step.stage)(self.rt, step)
        except Exception as exc:
            outcome = StepOutcome(
                Disposition.RETRY,
                delay_s=self.rt.retry_backoff_s,
                error={
                    "failure_kind": failure_kind_of(exc).value,
                    "detail": f"{type(exc).__name__}: {exc}",
                },
                note="handler raised; retrying under the step's own budget",
            )
        self.executed.append(step.id)
        return self.scheduler.apply(step, outcome)

    def run_once(self) -> str | None:
        """Take one workable step. Returns its id, or None if there was nothing to do."""
        rt = self.rt
        for candidate in rt.repo.ready_steps(self.scheduler.job_id, now=rt.now()):
            leased = self.lease(candidate.id)
            if leased is not None:
                self.run_step(leased)
                return leased.id
        return None

    def crash(self) -> None:
        """Stop dead. Leases stay held until they expire or `Scheduler.recover` reclaims them.

        Deliberately does nothing else: a worker that tidied up on the way out would not be
        testing anything, since the failures this has to survive are the ones where it does not
        get the chance.
        """
        self.executed.clear()

    def drain_queue_hints(self) -> int:
        """Consume every pending queue message without acting on it.

        Used to prove the property `queues` documents: the queue is a hint and the repository is
        the truth, so a film completes with every message discarded.
        """
        drained = 0
        for topic in Topic:
            while self.rt.queue.dequeue(topic.value) is not None:
                drained += 1
        return drained


@dataclass
class RunReport:
    waves: list[list[str]] = field(default_factory=list)
    stopped_because: str = ""

    @property
    def executed(self) -> list[str]:
        return [sid for wave in self.waves for sid in wave]

    def wave_of(self, step_id: str) -> int | None:
        for index, wave in enumerate(self.waves):
            if step_id in wave:
                return index
        return None


class Runner:
    """Drives a job to completion against fakes, deterministically."""

    def __init__(
        self,
        rt: Runtime,
        scheduler: Scheduler,
        *,
        worker: Worker | None = None,
        auto_approve_gates: bool = True,
    ) -> None:
        self.rt = rt
        self.scheduler = scheduler
        self.worker = worker or Worker(rt, scheduler)
        self.auto_approve_gates = auto_approve_gates

    def wave(self) -> list[str]:
        """One tick, then every step it made leasable.

        All leases are taken BEFORE any handler runs. Without that, step 1's completion would
        make step 2 leasable inside the same loop and the wave would silently become a serial
        run — which would make the parallelism assertions vacuous.
        """
        rt = self.rt
        self.scheduler.tick()
        if self.auto_approve_gates:
            self._approve_gates()

        leased = [
            step
            for candidate in rt.repo.ready_steps(self.scheduler.job_id, now=rt.now())
            if (step := self.worker.lease(candidate.id)) is not None
        ]
        for step in leased:
            self.worker.run_step(step)
        return [s.id for s in leased]

    def _approve_gates(self) -> None:
        for step in self.rt.repo.steps_with_status(
            self.scheduler.job_id, StepStatus.AWAITING_INPUT
        ):
            if step.stage in GATE_STAGES:
                self.scheduler.signal_gate(step.stage, step.item_key)

    def run(self, *, max_waves: int = 2000) -> RunReport:
        report = RunReport()
        for _ in range(max_waves):
            job = self.rt.repo.get_job(self.scheduler.job_id)
            if job.status in {
                JobStatus.COMPLETE,
                JobStatus.FAILED,
                JobStatus.CANCELLED,
                JobStatus.PAUSED,
            }:
                report.stopped_because = job.status.value
                return report

            wave = self.wave()
            if wave:
                report.waves.append(wave)
                continue

            # Nothing runnable now. If something is merely waiting on `not_before` — a deferred
            # poll, a backoff — jump the clock to it. This is the only place time moves, so a
            # test can read wall-clock behaviour off the report.
            if not self._advance_to_next_deadline():
                report.stopped_because = self._stall_reason()
                return report
        report.stopped_because = "max_waves exhausted"
        return report

    def _advance_to_next_deadline(self) -> bool:
        rt = self.rt
        now = rt.now()
        deadlines = [
            s.not_before
            for s in rt.repo.steps_with_status(self.scheduler.job_id, StepStatus.READY)
            if s.not_before > now
        ]
        if not deadlines:
            return False
        advance = getattr(rt.clock, "advance", None)
        if advance is None:  # pragma: no cover - only a ManualClock is used in tests
            return False
        advance(min(deadlines) - now)
        return True

    def _stall_reason(self) -> str:
        blocked = self.rt.repo.steps_with_status(
            self.scheduler.job_id,
            StepStatus.ESCALATED,
            StepStatus.FAILED,
            StepStatus.AWAITING_INPUT,
        )
        if blocked:
            detail = ", ".join(f"{s.stage.value}/{s.item_key}={s.status.value}" for s in blocked)
            return f"blocked: {detail}"
        return "no runnable work"


__all__ = ["RunReport", "Runner", "Worker"]
