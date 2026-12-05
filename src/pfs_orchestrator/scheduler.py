"""The scheduler tick, recovery, pause/resume, and the retry-extension of the graph.

`docs/01 §4`: *"A scheduler tick advances any step whose dependencies are satisfied."* That is
the whole algorithm, and everything hard about this section lives in what "advances" has to be
careful about:

* A **gate** step parks in `awaiting_input` instead of becoming workable, and waits for a human
  signal. Days is a normal outcome, not a timeout.
* A step whose dependency **escalated** stays `pending` rather than failing. The tail of a
  segment is legitimately blocked while the user chooses between the two suggested alternatives
  (`docs/04 §5`); failing it out would discard work the user is still deciding about.
* A **paused** job promotes nothing, and its already-`ready` steps are parked back to `pending`
  so no worker can pick one up between the pause and the next tick.
* **Recovery** is the part where a mistake costs real money, and it turns on one distinction:
  a generation step found `running` with an `external_task_id` has already spent and must be
  polled, never resubmitted. One found `running` inside the submit window — `submit_intent` set,
  no task id — may have spent with nothing to point at, so it is treated exactly like the stall
  race: resubmit, and absorb the possible duplicate ourselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pfs_contracts.domain.enums import FailureKind

from .graph import JobStepSpec, build_job_graph, clip_key, parse_clip_key, step_id
from .handlers import Disposition, StepOutcome, record_unbilled_generation
from .plan import SegmentPlan
from .queues import STARVATION_THRESHOLD_S, Topic, publish_ready
from .runtime import Runtime
from .state import GATE_STAGES, Job, JobStatus, JobStep, PauseReason, Stage, StepStatus


@dataclass
class TickReport:
    promoted: list[str] = field(default_factory=list)
    parked: list[str] = field(default_factory=list)  # gates now awaiting a human
    reclaimed: list[str] = field(default_factory=list)
    expired_reservations: list[str] = field(default_factory=list)
    #: `topic -> age of its oldest ready message`, for topics past the starvation threshold.
    #: Read from the queue rather than inferred from depth: a topic whose consumers have all
    #: died holds a flat depth while nothing progresses, so depth cannot tell idle from starved.
    starving: dict[str, float] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.promoted or self.parked or self.reclaimed)


class Scheduler:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.job_id = rt.plan.job_id

    # -- lifecycle ---------------------------------------------------------- #

    def start(self) -> Job:
        """Create the job and its graph. Idempotent: re-deriving the graph for a half-run job
        inserts nothing, because step ids are a deterministic function of the plan."""
        rt = self.rt
        try:
            job = rt.repo.get_job(self.job_id)
        except KeyError:
            job = Job(id=self.job_id, tenant_id=rt.plan.tenant_id, updated_at=rt.now())
            rt.repo.save_job(job)
        rt.repo.upsert_graph(build_job_graph(rt.plan))
        if job.status is JobStatus.CREATED:
            job.transition_to(JobStatus.PLANNING, now=rt.now())
            rt.repo.save_job(job)
        self.tick()
        return rt.repo.get_job(self.job_id)

    # -- the tick ----------------------------------------------------------- #

    def tick(self) -> TickReport:
        rt = self.rt
        now = rt.now()
        report = TickReport()

        expire = getattr(rt.ledger, "expire_due", None)
        if callable(expire):
            report.expired_reservations = expire(now=now)

        report.starving = {
            topic.value: age
            for topic in Topic
            if (age := rt.queue.oldest_ready_age_s(topic.value, now=now))
            > STARVATION_THRESHOLD_S
        }

        report.reclaimed = self.recover(only_expired=True)

        job = rt.repo.get_job(self.job_id)
        if job.status in {
            JobStatus.PAUSED,
            JobStatus.COMPLETE,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        }:
            return report

        # Statuses for the dependency test, and full rows only for the steps that might move.
        statuses = rt.repo.statuses(self.job_id)
        for step in rt.repo.steps_with_status(self.job_id, StepStatus.PENDING):
            if not all(statuses[d] is StepStatus.SUCCEEDED for d in step.depends_on):
                continue
            if step.stage in GATE_STAGES:
                step.transition_to(StepStatus.AWAITING_INPUT, now=now)
                rt.repo.save_step(step)
                report.parked.append(step.id)
                continue
            self._make_ready(step, now=now)
            report.promoted.append(step.id)

        self._sync_job_status()
        return report

    def _make_ready(self, step: JobStep, *, now: float, delay_s: float = 0.0) -> None:
        step.not_before = now + delay_s
        step.transition_to(StepStatus.READY, now=now)
        self.rt.repo.save_step(step)
        publish_ready(
            self.rt.queue,
            job_id=self.job_id,
            step_id=step.id,
            stage=step.stage,
            delay_s=delay_s,
        )

    def signal_gate(self, stage: Stage, item_key: str = "film") -> JobStep:
        """The human said yes. `awaiting_input -> ready` (`docs/03 §3`)."""
        if stage not in GATE_STAGES:
            raise ValueError(f"{stage.value} is not a gate")
        rt = self.rt
        step = rt.repo.get_step(step_id(self.job_id, stage, item_key))
        if step.status is not StepStatus.AWAITING_INPUT:
            raise RuntimeError(
                f"gate {stage.value} is {step.status.value}, not awaiting input; approving a "
                "gate whose dependencies have not finished would skip the review it exists for"
            )
        self._make_ready(step, now=rt.now())
        self._sync_job_status()
        return step

    # -- applying a handler's outcome -------------------------------------- #

    def apply(self, step: JobStep, outcome: StepOutcome) -> JobStep:
        rt = self.rt
        now = rt.now()
        if outcome.note:
            step.notes.append(outcome.note)
        if outcome.error is not None:
            step.error = outcome.error

        if outcome.disposition is Disposition.SUCCEEDED:
            step.output_ref = outcome.output_ref
            step.transition_to(StepStatus.SUCCEEDED, now=now)
            self._cache_if_accepted(step)

        elif outcome.disposition is Disposition.DEFER:
            # Delayed re-enqueue. NOT a retry: no attempt is consumed, because a provider that
            # is still making progress has not failed at anything.
            step.not_before = now + outcome.delay_s
            step.transition_to(StepStatus.READY, now=now)
            publish_ready(
                rt.queue,
                job_id=self.job_id,
                step_id=step.id,
                stage=step.stage,
                delay_s=outcome.delay_s,
            )

        elif outcome.disposition is Disposition.RETRY:
            step.attempt += 1
            if step.retries_exhausted:
                step.transition_to(StepStatus.ESCALATED, now=now)
                step.notes.append(
                    f"{step.attempt} of {step.max_attempts} attempts used; escalating rather "
                    "than retrying forever (docs/01 §7)"
                )
            else:
                step.transition_to(StepStatus.RETRYING, now=now)
                step.not_before = now + outcome.delay_s
                step.transition_to(StepStatus.READY, now=now)
                publish_ready(
                    rt.queue,
                    job_id=self.job_id,
                    step_id=step.id,
                    stage=step.stage,
                    delay_s=outcome.delay_s,
                )

        elif outcome.disposition is Disposition.RETRY_CLIP:
            clip_id, attempt = parse_clip_key(step.item_key)
            self.extend_for_retry(clip_id, attempt, outcome.repairs)
            # QC itself did its job — it produced a verdict. The clip is what failed.
            step.output_ref = outcome.output_ref
            step.transition_to(StepStatus.SUCCEEDED, now=now)

        elif outcome.disposition is Disposition.FAIL:
            step.attempt += 1
            step.transition_to(StepStatus.FAILED, now=now)

        elif outcome.disposition is Disposition.ESCALATE:
            step.transition_to(StepStatus.ESCALATED, now=now)

        elif outcome.disposition is Disposition.PAUSE_JOB:
            # Nothing was spent and no attempt was consumed, so the step must look exactly like
            # one that never ran. On resume the tick promotes it again.
            step.transition_to(StepStatus.PENDING, now=now)
            step.not_before = 0.0

        step.lease_owner = None
        step.lease_expires_at = 0.0
        rt.repo.save_step(step)

        if outcome.disposition is Disposition.PAUSE_JOB:
            self.pause(outcome.pause_reason or PauseReason.BALANCE, outcome.note)
        else:
            self._sync_job_status()
        return rt.repo.get_step(step.id)

    def _cache_if_accepted(self, step: JobStep) -> None:
        """Store a generation's output under its key ONLY once QC has accepted it.

        The whole subtlety of `docs/01 §5`. Generation is non-deterministic, so an input-hash
        cache is valid only for accepted output — caching at submit time would serve a rejected
        take straight back to the repair loop. So nothing is written when GENERATE succeeds;
        the write happens here, when QC passes, against the generation step's key.
        """
        rt = self.rt
        if step.stage is not Stage.QC or step.output_ref is None:
            return
        generate = rt.repo.get_step(step_id(self.job_id, Stage.GENERATE, step.item_key))
        if generate.input_hash:
            rt.cache.put(generate.input_hash, step.output_ref)

    # -- QC retry: a new attempt, not a resurrected step ------------------- #

    def extend_for_retry(self, clip_id: str, attempt: int, repairs: tuple[str, ...]) -> list[str]:
        """Add a fresh generate/poll/fetch/qc cycle for the next attempt of one clip.

        `succeeded` is terminal in the step state machine, so a rejected attempt's steps are
        left exactly as they are — with their `output_ref`, their attempt number and their
        spend on record — and attempt N+1 gets its own steps under `clip#N+1`. Anything that
        was waiting on `QC(clip#N)` is rewired onto `QC(clip#N+1)`, which is what keeps the
        chain frame and the segment's release from firing off a rejected take.
        """
        rt = self.rt
        now = rt.now()
        old_key = clip_key(clip_id, attempt)
        new_key = clip_key(clip_id, attempt + 1)
        segment = rt.plan.segment_of(clip_id)
        predecessor = rt.plan.predecessor_of(clip_id)

        gen_deps = [
            step_id(self.job_id, Stage.COMPILE, clip_id),
            step_id(self.job_id, Stage.RESERVE, segment.segment_id),
        ]
        if predecessor is not None:
            # Mirror `build_job_graph` exactly. A scripted film has no CHAIN_FRAME steps at all
            # -- a reference-mode clip cannot accept a frame -- so it chains on the
            # predecessor's QC step, and naming a chain_frame step here produced a KeyError in
            # the scheduler the first time a scripted clip was retried. Two places building the
            # same edge is the smell; they are kept adjacent and identical until there is one.
            gen_deps.append(
                step_id(
                    self.job_id,
                    Stage.QC if rt.plan.scripted else Stage.CHAIN_FRAME,
                    predecessor.clip_id,
                )
            )

        chain: list[JobStepSpec] = []
        previous: tuple[str, ...] = tuple(gen_deps)
        for stage in (Stage.GENERATE, Stage.POLL, Stage.FETCH, Stage.QC):
            ident = step_id(self.job_id, stage, new_key)
            chain.append(
                JobStepSpec(id=ident, stage=stage, item_key=new_key, depends_on=previous)
            )
            previous = (ident,)

        new_steps = [
            JobStep(
                id=spec.id,
                job_id=self.job_id,
                stage=spec.stage,
                item_key=spec.item_key,
                depends_on=spec.depends_on,
                max_attempts=spec.max_attempts,
                updated_at=now,
                # The repair ladder's rule ids ride on the new generation step, where they feed
                # `mutation_token` and guarantee the cache miss that makes the retry real.
                repairs=repairs if spec.stage is Stage.GENERATE else (),
            )
            for spec in chain
        ]
        rt.repo.insert_steps(new_steps)

        old_qc = step_id(self.job_id, Stage.QC, old_key)
        new_qc = step_id(self.job_id, Stage.QC, new_key)
        for candidate in rt.repo.steps(self.job_id):
            if old_qc in candidate.depends_on and candidate.id != new_qc:
                rt.repo.rewire(
                    candidate.id,
                    tuple(new_qc if d == old_qc else d for d in candidate.depends_on),
                )
        return [s.id for s in new_steps]

    # -- pause / resume ---------------------------------------------------- #

    def pause(self, reason: PauseReason, detail: str) -> Job:
        """Stop the job cleanly, with no orphaned reservation (AC-M1-07).

        Two things happen beyond the status change. Ready steps are parked back to `pending`, so
        a worker that ticks in between cannot lease one. And every reservation belonging to a
        segment with nothing in flight is released — a paused job must not sit on a tenant's
        credits. A segment that *does* have a submitted task keeps its reservation: those
        credits fund a generation the vendor is already running and will bill us for, and
        releasing them would let a concurrent job spend money we are about to owe. Those are
        still bounded, because reservations expire (`docs/03 §1` rule 3).
        """
        rt = self.rt
        now = rt.now()
        job = rt.repo.get_job(self.job_id)
        if job.status is not JobStatus.PAUSED:
            job.pause(reason, detail, now=now)
            rt.repo.save_job(job)

        for step in rt.repo.steps_with_status(self.job_id, StepStatus.READY):
            step.transition_to(StepStatus.PENDING, now=now)
            step.lease_owner = None
            step.lease_expires_at = 0.0
            rt.repo.save_step(step)

        for reservation in rt.ledger.open_reservations(self.job_id):
            if self._segment_in_flight(reservation.segment_id):
                continue
            rt.ledger.release(reservation.id, now=now)
        return rt.repo.get_job(self.job_id)

    def _segment_in_flight(self, segment_id: str) -> bool:
        rt = self.rt
        segment = next(s for s in rt.plan.segments if s.segment_id == segment_id)
        clip_ids = {c.clip_id for c in segment.clips}
        for step in rt.repo.steps(self.job_id):
            if step.stage is not Stage.POLL:
                continue
            if parse_clip_key(step.item_key)[0] not in clip_ids:
                continue
            generate = rt.repo.get_step(step_id(self.job_id, Stage.GENERATE, step.item_key))
            if generate.external_task_id is not None and step.status is not StepStatus.SUCCEEDED:
                return True
        return False

    def resume(self) -> bool:
        """Resume a paused job. Returns False if it cannot yet be resumed.

        Every completed step stays completed — that is the point of step-level state, and it is
        why a mid-run 402 costs nothing already generated (`docs/01 §4` requirement 3). The only
        work resume does is re-reserve the segments whose reservations the pause released; if
        the tenant still cannot afford one, the job stays paused rather than half-restarting.
        """
        rt = self.rt
        now = rt.now()
        job = rt.repo.get_job(self.job_id)
        if job.status is not JobStatus.PAUSED:
            return False

        from .handlers import handle_reserve  # local: handlers imports nothing from here

        for segment in rt.plan.segments:
            reserve = rt.repo.get_step(step_id(self.job_id, Stage.RESERVE, segment.segment_id))
            if reserve.status is not StepStatus.SUCCEEDED or self._segment_finished(segment):
                continue
            open_ids = {r.id for r in rt.ledger.open_reservations(self.job_id)}
            if reserve.output_ref in open_ids:
                continue
            outcome = handle_reserve(rt, reserve)
            if outcome.disposition is Disposition.PAUSE_JOB:
                rt.repo.save_job(job)
                return False
            reserve.output_ref = outcome.output_ref
            reserve.updated_at = now
            rt.repo.save_step(reserve)

        job.resume(now=now)
        rt.repo.save_job(job)
        self.tick()
        return True

    def _segment_finished(self, segment: SegmentPlan) -> bool:
        release = self.rt.repo.get_step(
            step_id(self.job_id, Stage.RELEASE, segment.segment_id)
        )
        return release.status is StepStatus.SUCCEEDED

    # -- recovery ---------------------------------------------------------- #

    def recover(self, *, owner: str | None = None, only_expired: bool = False) -> list[str]:
        """Reclaim steps a dead worker was holding. The zero-duplicate-spend guarantee.

        `only_expired` is the routine tick behaviour: a lease that has run out is fair game.
        Passing an `owner` is the explicit "this worker died" path, which reclaims its steps
        immediately rather than waiting out the lease.
        """
        rt = self.rt
        now = rt.now()
        reclaimed: list[str] = []
        for step in rt.repo.steps_with_status(self.job_id, StepStatus.RUNNING):
            if owner is not None and step.lease_owner != owner:
                continue
            if only_expired and step.lease_held_at(now):
                continue
            self._reclaim(step, now=now)
            reclaimed.append(step.id)
        return reclaimed

    def _reclaim(self, step: JobStep, *, now: float) -> None:
        rt = self.rt
        step.lease_owner = None
        step.lease_expires_at = 0.0

        if step.stage is Stage.GENERATE and step.external_task_id is not None:
            # The submit landed and the reference is on record. Resubmitting here would pay a
            # second time for a clip already generating, so the step completes and POLL adopts
            # the task. This single branch is AC-M1-06: zero duplicated work, zero duplicated
            # spend.
            step.output_ref = step.external_task_id
            step.submit_intent = None
            step.notes.append(
                "recovered: submit had already landed, adopting the external task rather than "
                "resubmitting"
            )
            step.transition_to(StepStatus.SUCCEEDED, now=now)
            rt.repo.save_step(step)
            return

        if step.stage is Stage.GENERATE and step.submit_intent is not None:
            # Killed INSIDE the submit window. The provider may or may not have accepted the
            # request, and we have no reference either way. Same shape as the stall race on an
            # uncancellable task, so the same answer: resubmit, and absorb the possible
            # duplicate ourselves rather than either billing the user twice or abandoning a
            # clip we may already have paid for (`CLAUDE.md` rule 7).
            clip = rt.plan.clip(parse_clip_key(step.item_key)[0])
            step.absorbed = True
            step.submit_intent = None
            record_unbilled_generation(
                rt,
                step,
                clip,
                kind=FailureKind.STALLED,
                absorbed=True,
                note=(
                    "worker died inside the submit window; possible orphaned generation with "
                    "no task reference, absorbed rather than billed"
                ),
            )
            step.notes.append("recovered: ambiguous submit, absorbing any duplicate")
            step.transition_to(StepStatus.READY, now=now)
            rt.repo.save_step(step)
            publish_ready(
                rt.queue, job_id=self.job_id, step_id=step.id, stage=step.stage
            )
            return

        # Every other stage is idempotent by construction: it either recomputes a deterministic
        # artifact or re-reads an external task it did not create.
        step.notes.append("recovered: lease reclaimed, step re-queued")
        step.transition_to(StepStatus.READY, now=now)
        rt.repo.save_step(step)
        publish_ready(rt.queue, job_id=self.job_id, step_id=step.id, stage=step.stage)

    # -- job status -------------------------------------------------------- #

    _GENERATION_STAGES = frozenset(
        {
            Stage.RESERVE,
            Stage.COMPILE,
            Stage.GENERATE,
            Stage.POLL,
            Stage.FETCH,
            Stage.QC,
            Stage.CHAIN_FRAME,
            Stage.RELEASE,
        }
    )

    def _sync_job_status(self) -> Job:
        """Derive the job's phase from its steps.

        Derived rather than tracked, because the steps are the truth: any independently
        maintained job status is a second source that will disagree with them the first time a
        worker dies at an inconvenient moment. An illegal derived transition is left alone
        rather than forced — a job in a terminal or paused state stays there until something
        explicitly resumes it.

        A job is "at a gate" from the moment the gate step is reachable until it actually
        succeeds — `awaiting_input`, and also `ready`/`running` once a human has approved it.
        Treating only `awaiting_input` as being at the gate would drop the job back to
        `planning` for the instant between approval and the step completing, and `docs/03 §3`
        has no `planning -> generating` edge for it to climb back out through: the documented
        route into generation is `awaiting_gate_b -> generating`, and that is the one taken here.
        `awaiting_gate_a -> planning` IS a documented edge — it is the second planning pass, the
        one that produces the storyboard — so that transition happens normally.
        """
        rt = self.rt
        job = rt.repo.get_job(self.job_id)
        if job.status in {
            JobStatus.PAUSED,
            JobStatus.COMPLETE,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        }:
            # A paused job stays paused until something explicitly resumes it. Deriving here
            # would undo the pause the moment another segment's in-flight step completed —
            # `paused -> generating` is a legal edge, and it is `resume`'s to take, not this
            # method's. That is how a 402 in one segment gets silently un-paused by a sibling.
            return job
        by_stage = rt.repo.stage_statuses(self.job_id)

        def any_status(stage: Stage, *statuses: StepStatus) -> bool:
            return bool(by_stage.get(stage, set()) & set(statuses))

        active = (StepStatus.READY, StepStatus.RUNNING, StepStatus.RETRYING)
        done = (StepStatus.SUCCEEDED,)
        at_gate = (StepStatus.AWAITING_INPUT, *active)

        if any_status(Stage.DELIVER, *done):
            target = JobStatus.COMPLETE
        elif any_status(Stage.DELIVER, *active):
            target = JobStatus.DELIVERING
        elif any_status(Stage.ASSEMBLE, *active, *done):
            target = JobStatus.ASSEMBLING
        elif any_status(Stage.GATE_B, *at_gate):
            target = JobStatus.AWAITING_GATE_B
        elif any_status(Stage.GATE_B, *done) or any(
            by_stage.get(stage, set()) & {*active, *done} for stage in self._GENERATION_STAGES
        ):
            target = JobStatus.GENERATING
        elif any_status(Stage.GATE_A, *at_gate):
            target = JobStatus.AWAITING_GATE_A
        else:
            target = JobStatus.PLANNING

        if target is not job.status and job.can_transition_to(target):
            job.transition_to(target, now=rt.now())
            rt.repo.save_job(job)
        return rt.repo.get_job(self.job_id)


__all__ = ["Scheduler", "TickReport"]
