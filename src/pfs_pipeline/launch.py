"""The real `JobLauncher`: an API launch that actually runs the orchestrator.

`pfs_api.memory.RecordingJobLauncher` "records launches instead of running them". This drives S6
for real — builds the job, its graph, and every step through to the assembled film.

The one thing this module must not become is a second scheduler. Everything below is either a
lookup, a decision the API already made being handed over, or a call into `Scheduler`/`Runner`.
Where the orchestrator has no affordance for something the API asks for, this refuses and names
the CCR rather than reaching into the step state machine from outside — a launcher that drove
`JobStep.transition_to` by hand would be a second implementation of `docs/03 §3`, and the first
one to disagree with it would do so on a paid film.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pfs_api.identity import TenantScope
from pfs_api.records import EscalationResolution, LaunchRequest
from pfs_orchestrator.graph import clip_key, step_id
from pfs_orchestrator.runtime import Runtime
from pfs_orchestrator.scheduler import Scheduler
from pfs_orchestrator.state import JobStatus, Stage, StepStatus
from pfs_orchestrator.worker import Runner, RunReport

from .compose import Pipeline, rebind_job


@runtime_checkable
class RuntimeSource(Protocol):
    """Where a launch gets the `Runtime` for one job.

    A port, and one with no default anywhere in this module, because building a `Runtime` means
    choosing a `VideoModel` — the paid action — and a planned `Pipeline` for that project. Neither
    is something a launcher may invent on the caller's behalf.
    """

    def runtime_for(self, request: LaunchRequest) -> Runtime: ...


class UnknownJob(LookupError):
    """This launcher never launched that job, so it holds no steps for it.

    In this build the two facts are the same fact: `StepRepository` is in-memory and per-process,
    so a job this process did not launch has no steps here to stop or resume. That equivalence is
    exactly what a durable repository breaks — see `OrchestratorJobLauncher.cancel`.
    """


class EscalationUnsupported(RuntimeError):
    """The orchestrator has no path for the decision a human just made.

    Raised rather than swallowed. See `OrchestratorJobLauncher.resolve_escalation` and
    `docs/ccr/orchestrator-cannot-apply-an-escalation-decision.md`.
    """


def run_inline(runtime: Runtime, scheduler: Scheduler) -> RunReport:
    """Drive the film to a stop in the calling thread.

    Right for a test, a CLI or a worker process whose whole job is this film. **Wrong behind an
    HTTP request**: `POST /jobs` answers 202 and a real film is ~20 minutes of wall clock, so a
    server wiring this driver into a route would hold the connection open for the entire run.
    That is a deployment decision, which is why it is a parameter.

    Gates are auto-signalled here, and that is not a bypass of `CLAUDE.md` rule 8. `POST /jobs`
    refuses to launch at all unless Gate A is approved and Gate B is approved *with an explicit
    retry budget* (`pfs_api/routers/jobs.py`), so by the time a launch reaches this function both
    approvals exist and are on the record; the orchestrator's gate step exists to record one, not
    to collect it (`handlers.handle_gate`).
    """
    return Runner(runtime, scheduler, auto_approve_gates=True).run()


#: `(runtime, scheduler) -> anything`. The return value is kept on the launcher for inspection
#: and is never interpreted here.
Driver = Callable[[Runtime, Scheduler], object]

#: `(pipeline, request) -> Runtime`. Whatever calls `build_runtime`, and therefore whatever chooses
#: the `VideoModel`. Kept as a callable rather than folded into `PipelineRuntimes` so the paid
#: decision stays at the call site that means it.
RuntimeBuilder = Callable[["Pipeline", LaunchRequest], Runtime]


@dataclass
class PipelineRuntimes:
    """A `RuntimeSource` over pipelines that have already planned, by `(tenant, project)`.

    Thin on purpose. The one thing it does that a dictionary lookup does not is re-bind the film
    to the job id the API minted (`compose.rebind_job`) — the step ids are derived from it, so a
    runtime built under the placeholder job id would generate a film the API cannot see.
    """

    build: RuntimeBuilder
    pipelines: dict[tuple[str, str], Pipeline] = field(default_factory=dict)

    def remember(self, tenant_id: str, project_id: str, pipeline: Pipeline) -> None:
        self.pipelines[(tenant_id, project_id)] = pipeline

    def runtime_for(self, request: LaunchRequest) -> Runtime:
        try:
            pipeline = self.pipelines[(request.tenant_id, request.project_id)]
        except KeyError:
            raise UnknownJob(
                f"no planned film for project {request.project_id!r} of tenant "
                f"{request.tenant_id!r}; stages 1-7 have to have run before a launch"
            ) from None
        bound = rebind_job(pipeline, job_id=request.job_id, tenant_id=request.tenant_id)
        return self.build(bound, request)


@dataclass
class OrchestratorJobLauncher:
    """`pfs_api.repositories.JobLauncher`, driving the real orchestrator."""

    runtimes: RuntimeSource
    driver: Driver = run_inline
    #: Every job this launcher started, by job id. Cancellation and any later resolution need the
    #: `Runtime` that owns the job's steps, and there is no registry of those anywhere else.
    live: dict[str, tuple[Runtime, Scheduler]] = field(default_factory=dict)
    launched: list[LaunchRequest] = field(default_factory=list)
    outcomes: list[object] = field(default_factory=list)
    #: Cancellations for jobs this process never launched, kept rather than dropped so the count
    #: is visible to a caller that wants to assert on it.
    unknown_cancels: list[tuple[str, str]] = field(default_factory=list)
    resolutions: list[EscalationResolution] = field(default_factory=list)

    # -- launch ------------------------------------------------------------- #

    def launch(self, request: LaunchRequest) -> None:
        """Run a whole film, or extend a live one by a single clip's regeneration."""
        self.launched.append(request)
        if request.clip_id is not None:
            self._regenerate(request)
            return

        runtime, scheduler = self._start(request)
        self.outcomes.append(self.driver(runtime, scheduler))

    def _start(self, request: LaunchRequest) -> tuple[Runtime, Scheduler]:
        runtime = self.runtimes.runtime_for(request)
        if runtime.plan.job_id != request.job_id:
            # Every step id is `job:stage:item_key`, so a plan carrying a different job id would
            # build a whole graph the API can never address, and `GET /jobs/{id}` would report a
            # job with no steps while a film generated somewhere else entirely.
            raise ValueError(
                f"runtime plan is for job {runtime.plan.job_id!r} but the launch is for "
                f"{request.job_id!r}; step ids are derived from the job id, so the two must match"
            )
        if runtime.plan.tenant_id != request.tenant_id:
            raise ValueError(
                f"runtime plan belongs to tenant {runtime.plan.tenant_id!r}, not "
                f"{request.tenant_id!r}"
            )
        # The retry budget the user approved at Gate B, carried onto the plan the orchestrator
        # prices from. `handle_reserve` reserves `retry_budget` attempts per clip and `handle_qc`
        # stops repairing at it, so a runtime built with a different number would either reserve
        # money nobody approved or stop short of the attempts they paid for. `FilmPlan` validates
        # the 1-3 range itself (`docs/06 §5.2`).
        runtime.plan = runtime.plan.model_copy(
            update={"retry_budget": request.retry_budget_per_clip}
        )
        scheduler = Scheduler(runtime)
        scheduler.start()
        self.live[request.job_id] = (runtime, scheduler)
        return runtime, scheduler

    def _regenerate(self, request: LaunchRequest) -> None:
        """One clip again, at the user's request and on their money (`docs/06 §5.2`).

        Two refusals, both because the alternative would be this package authoring something it
        does not own:

        * A different `device_family` needs a new `TransitionSpec` for that join, and only S4 may
          write one. The route in is a re-plan (`Replanner`), which is a different call.
        * A job that has already finished cannot be extended: `COMPLETE` is terminal in the job
          state machine with no outgoing edge, deliberately, and re-opening it from here would be
          this package overruling `docs/03 §3`.
        """
        clip_id = request.clip_id
        assert clip_id is not None  # only called when set
        if request.device_family:
            raise ValueError(
                f"regenerating {clip_id!r} as {request.device_family!r} needs a new "
                "TransitionSpec for that join, which only the planner may author. Re-plan the "
                "storyboard through the Replanner port, then regenerate"
            )
        runtime, scheduler = self._require(request.job_id)
        job = runtime.repo.get_job(request.job_id)
        if job.status in {JobStatus.COMPLETE, JobStatus.FAILED, JobStatus.CANCELLED}:
            raise ValueError(
                f"job {request.job_id} is {job.status.value} and the job state machine has no "
                f"edge out of it, so clip {clip_id!r} cannot be regenerated on this job"
            )
        attempt = self._latest_attempt(runtime, clip_id)
        scheduler.extend_for_retry(clip_id, attempt, repairs=())
        self.outcomes.append(self.driver(runtime, scheduler))

    def _latest_attempt(self, runtime: Runtime, clip_id: str) -> int:
        """The highest attempt that has a QC step, which is the one a retry follows.

        Derived from the steps rather than counted: a worker that restarted mid-repair must
        reconstruct the same key rather than guess at a counter, which is why `clip_key` puts the
        attempt in the item key in the first place.
        """
        attempt = 1
        while True:
            try:
                runtime.repo.get_step(
                    step_id(runtime.plan.job_id, Stage.QC, clip_key(clip_id, attempt + 1))
                )
            except KeyError:
                return attempt
            attempt += 1

    # -- cancel ------------------------------------------------------------- #

    def cancel(self, scope: TenantScope, job_id: str) -> None:
        """Stop the job so no worker takes another step of it.

        Credits are **not** touched here: the API released the open reservations before calling
        (`DELETE /jobs/{jobId}`), and consumed credits stay consumed because the vendor billed us
        for those generations. A second release from this side would be a double release.

        A job this launcher never started is recorded and left alone, because in this build there
        is genuinely nothing to stop — the step repository is in-memory and per-process, so a job
        absent from `live` has no steps here. **That stops being true the moment the repository is
        durable**: then a job could be running in another process, and cancel would have to reach
        it through the queue or the database rather than through this dictionary.
        """
        found = self.live.get(job_id)
        if found is None:
            self.unknown_cancels.append((scope.tenant_id, job_id))
            return
        runtime, _ = found
        job = runtime.repo.get_job(job_id)
        if job.status in {JobStatus.COMPLETE, JobStatus.FAILED, JobStatus.CANCELLED}:
            return
        job.transition_to(JobStatus.CANCELLED, now=runtime.now())
        runtime.repo.save_job(job)

    # -- escalations -------------------------------------------------------- #

    def resolve_escalation(self, resolution: EscalationResolution) -> None:
        """**Refused, loudly.** The orchestrator has no path for either decision.

        Both legal decisions are blocked by a shape rather than by a missing call, which is why
        this raises instead of doing something that looks wired:

        * `accept_as_is` — the escalated QC step's only outgoing edge is back to `ready`
          (`state.STEP_TRANSITIONS`), and a ready QC step re-runs `handle_qc`, which measures the
          same file and escalates identically. The one thing that would work is forbidden by the
          decision's own contract: `EscalationResolution` states the QC verdict is *not* rewritten
          to `pass`, because the clip was accepted **despite** the measurement. AC-G-04 needs this
          to work — `clip_14` (41% frozen) is in the reference film on exactly these grounds.
        * `drop_clip` — `handle_assemble` requires an accepted take for *every* clip in the plan
          and fails the step otherwise, on purpose: "a film quietly short one clip is the worst
          possible output: it looks finished". There is no representation of a dropped clip, so a
          film cannot be assembled without one.

        Filed as `docs/ccr/orchestrator-cannot-apply-an-escalation-decision.md`. The resolution is
        recorded here first, so what a human decided is not lost with the exception.
        """
        self.resolutions.append(resolution)
        raise EscalationUnsupported(
            f"clip {resolution.clip_id!r} of job {resolution.job_id!r} was resolved as "
            f"{resolution.decision.value!r}, and the orchestrator has no path to apply it: an "
            "escalated QC step can only return to `ready`, which re-judges the same file, and "
            "assembly requires an accepted take for every planned clip. This needs an S6 "
            "affordance — see docs/ccr/orchestrator-cannot-apply-an-escalation-decision.md"
        )

    # -- helpers ------------------------------------------------------------ #

    def _require(self, job_id: str) -> tuple[Runtime, Scheduler]:
        found = self.live.get(job_id)
        if found is None:
            raise UnknownJob(
                f"job {job_id!r} was not launched by this launcher, so its steps do not exist "
                "here. The step repository is per-process in this build"
            )
        return found

    def report(self, job_id: str) -> dict[str, str]:
        """`step_id -> status` for a launched job, for a caller that wants to see where it got to.

        Read off the repository rather than remembered: the repository is the truth, and a
        launcher keeping its own copy of step state would be the second source that disagrees.
        """
        runtime, scheduler = self._require(job_id)
        return {
            step.id: step.status.value for step in runtime.repo.steps(scheduler.job_id)
        }

    def stalled_steps(self, job_id: str) -> list[str]:
        """Steps that are blocking the job: escalated, failed or waiting on a human."""
        runtime, scheduler = self._require(job_id)
        return [
            step.id
            for step in runtime.repo.steps_with_status(
                scheduler.job_id,
                StepStatus.ESCALATED,
                StepStatus.FAILED,
                StepStatus.AWAITING_INPUT,
            )
        ]


__all__ = [
    "Driver",
    "EscalationUnsupported",
    "OrchestratorJobLauncher",
    "PipelineRuntimes",
    "RuntimeBuilder",
    "RuntimeSource",
    "UnknownJob",
    "run_inline",
]
