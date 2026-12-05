"""`drive` — the production driver `SystemClock` says has to exist.

`worker.Runner` is a TEST driver, and its own docstrings say so. When nothing is runnable it
calls `rt.clock.advance(...)` to jump to the next deadline, and `SystemClock` deliberately has
no `advance`: *"on a real clock that would mean fast-forwarding time itself, so its absence is
what makes Runner stop and wait rather than pretend. A production driver polls; only a test
advances."*

The production driver was never written. So a real film ran, submitted all six generations,
and then stopped at `stopped_because="no runnable work"` — with every POLL step sitting in
READY, ten seconds in the future, and $2.80 of video already generating on the provider. The
step statuses were all correct. Nothing was there to wait for them.

That is what this module is. It reuses `Runner.wave()` unchanged, because leasing, gate
approval and handler dispatch are the orchestrator's and copying them here would be a second
implementation of the scheduler. The ONLY thing it adds is the behaviour of time: it jumps the
clock when the clock can be jumped, exactly as `Runner` does, and **sleeps when it cannot**.

Both halves are needed. Sleeping unconditionally would hang on a `ManualClock` — `now()` is
unchanged after the sleep, so the deadline stays in the future and the driver waits again,
forever. Jumping unconditionally is what `Runner` already does, and it is what stops a real
film.

**Read this before running it against a real provider.** `build_runtime` has no default `repo`
for a reason it states plainly, and this is that reason arriving: an `InMemoryStepRepository`
holds every external task id in one process's memory. If the process ends before the film does,
the ids are gone, and the ids are the only record of what was paid for. Recovery then depends on
the provider having a way to list recent tasks, which is luck rather than design. For anything
that matters, pass a durable repository.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pfs_orchestrator.runtime import Runtime
from pfs_orchestrator.scheduler import Scheduler
from pfs_orchestrator.state import JobStatus, StepStatus
from pfs_orchestrator.worker import Runner

#: Never sleep longer than this in one go, however far off the deadline is. A long single sleep
#: is indistinguishable from a hang to whoever is watching, and it makes a KeyboardInterrupt
#: land somewhere unhelpful.
MAX_SLEEP_S = 30.0

#: Guard against a step whose `not_before` is far in the future -- a long backoff -- silently
#: turning into an all-night run. Raised rather than lowered if a film legitimately needs it.
DEFAULT_TIMEOUT_S = 3600.0


@dataclass
class DriveReport:
    waves: list[list[str]] = field(default_factory=list)
    stopped_because: str = ""
    slept_s: float = 0.0

    @property
    def executed(self) -> list[str]:
        return [step for wave in self.waves for step in wave]


def drive(
    runtime: Runtime,
    scheduler: Scheduler,
    *,
    approve_gates: bool = True,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    on_wave: object = None,
) -> DriveReport:
    """Run one job to a real stop, waiting on the real clock when there is nothing to do.

    `approve_gates=True` auto-approves Gate A and Gate B, which is right for an unattended
    smoke run and **wrong for a film anyone will watch**: `CLAUDE.md` rule 8 exists because the
    reference photo folder held memorial-ceremony photos alongside party shots. Pass False and
    approve them yourself when a person should be looking.

    `on_wave` is called with each wave's step ids, so a caller can print progress. A real film
    takes minutes per clip and a driver that prints nothing looks broken.
    """
    runner = Runner(runtime, scheduler, auto_approve_gates=approve_gates)
    report = DriveReport()
    started = time.monotonic()

    # Start the scheduler if the caller has not. `Runner.run` silently assumes a started job and
    # `repo.get_job` raises KeyError when there is none -- an unhelpful failure for a driver
    # whose whole job is to run a film, and one that cost a run. Idempotent: `start()` on an
    # already-started job is a no-op, so calling it here is safe either way.
    try:
        runtime.repo.get_job(scheduler.job_id)
    except KeyError:
        scheduler.start()

    while True:
        job = runtime.repo.get_job(scheduler.job_id)
        if job.status in {
            JobStatus.COMPLETE,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.PAUSED,
        }:
            report.stopped_because = job.status.value
            return report

        wave = runner.wave()
        if wave:
            report.waves.append(wave)
            if callable(on_wave):
                on_wave(wave)
            continue

        # Nothing runnable NOW. The difference between "the film is finished" and "a poll is
        # due in ten seconds" is this list, and `Runner` cannot tell them apart on a real clock.
        now = runtime.now()
        deadlines = [
            step.not_before
            for step in runtime.repo.steps_with_status(scheduler.job_id, StepStatus.READY)
            if step.not_before > now
        ]
        if not deadlines:
            report.stopped_because = runner._stall_reason()
            return report
        if time.monotonic() - started > timeout_s:
            report.stopped_because = (
                f"timed out after {timeout_s:.0f}s with work still pending. Nothing is lost: "
                "every submitted task is still recorded on its step, so a resumed drive picks "
                "them up rather than resubmitting"
            )
            return report

        # Prefer JUMPING the clock when the clock can be jumped. Sleeping on a clock that does
        # not move by itself gets nowhere: a ManualClock's `now()` is unchanged after the sleep,
        # so the same deadline is still in the future and the driver sleeps again, forever. That
        # made this module's own first test hang rather than fail, which is worse.
        advance = getattr(runtime.clock, "advance", None)
        if advance is not None:
            advance(min(deadlines) - now)
            continue
        # A real clock cannot be jumped, so waiting is the only way to reach the deadline.
        wait = min(max(0.0, min(deadlines) - now), MAX_SLEEP_S)
        time.sleep(wait)
        report.slept_s += wait


__all__ = ["DEFAULT_TIMEOUT_S", "MAX_SLEEP_S", "DriveReport", "drive"]
