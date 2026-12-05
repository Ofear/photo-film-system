"""The scheduler tick, gates, leases, delayed re-enqueue, and the queue's real role."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import QCVerdict, Severity
from pfs_orchestrator.graph import step_id
from pfs_orchestrator.ports import FakeQCJudge, qc_reject
from pfs_orchestrator.queues import STAGE_TOPIC, Topic, topic_for
from pfs_orchestrator.repository import LeaseLost
from pfs_orchestrator.simulation import build_film_plan, build_simulation
from pfs_orchestrator.state import Stage, StepStatus
from pfs_orchestrator.worker import Worker

JOB = "job-1"


def sid(stage: Stage, item_key: str = "film") -> str:
    return step_id(JOB, stage, item_key)


# --------------------------------------------------------------------------- #
# Dependency resolution
# --------------------------------------------------------------------------- #


def test_start_creates_every_step_pending_except_the_roots(tiny_sim):
    steps = tiny_sim.repo.steps(JOB)
    assert steps
    ready = {s.stage for s in steps if s.status is StepStatus.READY}
    assert ready == {Stage.INGEST}  # nothing else has its dependencies met


def test_a_step_is_promoted_only_when_every_dependency_has_succeeded(tiny_sim):
    curate = sid(Stage.CURATE)
    assert tiny_sim.repo.get_step(curate).status is StepStatus.PENDING

    # One wave of INGEST, one of UNDERSTAND. Curate is only promoted by the tick that follows.
    tiny_sim.runner.wave()
    assert tiny_sim.repo.get_step(curate).status is StepStatus.PENDING
    tiny_sim.runner.wave()
    tiny_sim.scheduler.tick()
    assert tiny_sim.repo.get_step(curate).status is StepStatus.READY

    understand = [s for s in tiny_sim.repo.steps(JOB) if s.stage is Stage.UNDERSTAND]
    assert all(s.status is StepStatus.SUCCEEDED for s in understand)


def test_a_step_whose_dependency_escalated_stays_pending_rather_than_failing(tmp_path):
    """The tail of a segment is legitimately blocked while the user chooses between the two
    suggested alternatives (`docs/04 §5`)."""
    qc = FakeQCJudge(
        script={
            "clip-01": [
                qc_reject(
                    "clip-01",
                    verdict=QCVerdict.ESCALATE,
                    rules=("V1",),
                    metric="dissolve_ratio",
                    reason="both scenes stay visible through the change",
                    severity=Severity.BLOCKING,
                )
            ]
        }
    )
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=4, segments=2), qc=qc)
    sim.start()
    report = sim.runner.run()

    assert sim.repo.get_step(sid(Stage.QC, "clip-01")).status is StepStatus.ESCALATED
    assert sim.repo.get_step(sid(Stage.GENERATE, "clip-02")).status is StepStatus.PENDING
    assert "blocked" in report.stopped_because
    # The other segment is untouched: a failure inside a segment blocks only that segment's tail.
    assert sim.repo.get_step(sid(Stage.QC, "clip-04")).status is StepStatus.SUCCEEDED


# --------------------------------------------------------------------------- #
# Human gates
# --------------------------------------------------------------------------- #


def test_a_gate_parks_in_awaiting_input_and_waits(tmp_path):
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=2, segments=1), auto_approve_gates=False
    )
    sim.start()
    sim.runner.run()

    gate = sim.repo.get_step(sid(Stage.GATE_A))
    assert gate.status is StepStatus.AWAITING_INPUT
    assert sim.repo.get_job(JOB).status.value == "awaiting_gate_a"


def test_a_gate_can_wait_for_days_without_timing_out(tmp_path):
    """`docs/01 §4` requirement 4: a job can pause for days awaiting a signal."""
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=2, segments=1), auto_approve_gates=False
    )
    sim.start()
    sim.runner.run()
    sim.advance(5 * 24 * 3600)
    sim.scheduler.tick()

    assert sim.repo.get_step(sid(Stage.GATE_A)).status is StepStatus.AWAITING_INPUT

    sim.scheduler.signal_gate(Stage.GATE_A)
    assert sim.repo.get_step(sid(Stage.GATE_A)).status is StepStatus.READY


def test_approving_a_gate_that_is_not_yet_reachable_is_refused(tiny_sim):
    with pytest.raises(RuntimeError, match="not awaiting input"):
        tiny_sim.scheduler.signal_gate(Stage.GATE_B)


def test_signalling_a_non_gate_stage_is_refused(tiny_sim):
    with pytest.raises(ValueError, match="not a gate"):
        tiny_sim.scheduler.signal_gate(Stage.GENERATE, "clip-01")


def test_the_job_walks_the_documented_phases(tiny_sim):
    """`docs/03 §3`, including BOTH planning passes: the second is the one that turns an
    approved photo set into the storyboard Gate B reviews."""
    seen = [tiny_sim.repo.get_job(JOB).status.value]

    def sample() -> None:
        status = tiny_sim.repo.get_job(JOB).status.value
        if status != seen[-1]:
            seen.append(status)

    for _ in range(4000):
        tiny_sim.scheduler.tick()
        sample()
        for gate in (Stage.GATE_A, Stage.GATE_B):
            step = tiny_sim.repo.get_step(sid(gate))
            if step.status is StepStatus.AWAITING_INPUT:
                tiny_sim.scheduler.signal_gate(gate)
                sample()
        if tiny_sim.worker.run_once() is None and not tiny_sim.runner._advance_to_next_deadline():
            break
        sample()

    assert seen == [
        "planning",
        "awaiting_gate_a",
        "planning",
        "awaiting_gate_b",
        "generating",
        "assembling",
        "delivering",
        "complete",
    ]


# --------------------------------------------------------------------------- #
# Leases: the single-writer guarantee
# --------------------------------------------------------------------------- #


def test_only_one_worker_can_lease_a_step(tiny_sim):
    step = tiny_sim.repo.ready_steps(JOB, now=tiny_sim.clock.now())[0]
    first = Worker(tiny_sim.rt, tiny_sim.scheduler, "w1")
    second = Worker(tiny_sim.rt, tiny_sim.scheduler, "w2")

    assert first.lease(step.id) is not None
    assert second.lease(step.id) is None


def test_a_leased_step_is_not_offered_again(tiny_sim):
    step = tiny_sim.repo.ready_steps(JOB, now=tiny_sim.clock.now())[0]
    Worker(tiny_sim.rt, tiny_sim.scheduler, "w1").lease(step.id)
    assert step.id not in {s.id for s in tiny_sim.repo.ready_steps(JOB, now=tiny_sim.clock.now())}


def test_an_expired_lease_is_reclaimed_so_a_dead_worker_cannot_park_a_step(tiny_sim):
    step = tiny_sim.repo.ready_steps(JOB, now=tiny_sim.clock.now())[0]
    Worker(tiny_sim.rt, tiny_sim.scheduler, "w1").lease(step.id)

    tiny_sim.advance(tiny_sim.rt.lease_ttl_s + 1)
    assert tiny_sim.scheduler.tick().reclaimed == [step.id]
    assert tiny_sim.repo.get_step(step.id).status is StepStatus.READY


def test_a_write_through_a_lost_lease_is_refused(tiny_sim):
    step = tiny_sim.repo.ready_steps(JOB, now=tiny_sim.clock.now())[0]
    leased = Worker(tiny_sim.rt, tiny_sim.scheduler, "w1").lease(step.id)
    assert leased is not None

    stolen = tiny_sim.repo.get_step(step.id)
    stolen.lease_owner = "w2"
    with pytest.raises(LeaseLost):
        tiny_sim.repo.save_step(stolen)


# --------------------------------------------------------------------------- #
# Delayed re-enqueue for polling
# --------------------------------------------------------------------------- #


def test_a_poll_defers_itself_instead_of_blocking_a_worker(tmp_path):
    """`docs/03 §3`: a poll sets `not_before = now + 10s` and returns to `ready`. It never
    holds a worker for the three minutes a generation takes (`docs/01 §3`)."""
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=1, segments=1), polls_until_done=3
    )
    sim.start()
    poll_id = sid(Stage.POLL, "clip-01")

    while sim.repo.get_step(poll_id).status is StepStatus.PENDING:
        sim.runner.wave()
    sim.runner.wave()  # first poll

    poll = sim.repo.get_step(poll_id)
    assert poll.status is StepStatus.READY
    assert poll.not_before == sim.clock.now() + sim.rt.poll_delay_s
    assert poll.attempt == 1, "a poll is not an attempt: nothing failed"

    assert poll_id not in {s.id for s in sim.repo.ready_steps(JOB, now=sim.clock.now())}
    sim.advance(sim.rt.poll_delay_s)
    assert poll_id in {s.id for s in sim.repo.ready_steps(JOB, now=sim.clock.now())}


def test_polling_never_gives_up_while_the_task_is_alive(tmp_path):
    """`docs/01 §4`. 40 polls of a healthy task consume no attempts."""
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=1, segments=1), polls_until_done=40
    )
    sim.start()
    sim.runner.run()

    poll = sim.repo.get_step(sid(Stage.POLL, "clip-01"))
    assert poll.status is StepStatus.SUCCEEDED
    assert poll.attempt == 1
    assert len(sim.model.submitted) == 1


# --------------------------------------------------------------------------- #
# The queue is a hint; the repository is the truth
# --------------------------------------------------------------------------- #


def test_a_film_completes_with_every_queue_message_discarded(tmp_path):
    """`FakeQueue.ack` is a no-op and its `dequeue` removes the message, so a crash between the
    two loses it. If the queue were the source of truth that would be a permanently stuck film."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=4, segments=2))
    sim.start()

    drained = 0
    for _ in range(300):
        drained += sim.worker.drain_queue_hints()
        if not sim.runner.wave() and not sim.runner._advance_to_next_deadline():
            break

    assert drained > 0
    assert sim.repo.get_job(JOB).status.value == "complete"
    assert all(t == 0 for t in (sim.queue.depth(topic.value) for topic in Topic))


def test_work_is_routed_to_the_right_worker_class(tiny_sim):
    """`docs/01 §3`: four worker classes because their resource profiles differ sharply."""
    assert set(STAGE_TOPIC) == set(Stage)
    assert topic_for(Stage.GENERATE) is Topic.GENERATION
    assert topic_for(Stage.POLL) is Topic.GENERATION
    assert topic_for(Stage.ASSEMBLE) is Topic.MEDIA
    assert topic_for(Stage.UNDERSTAND) is Topic.ANALYSIS
    assert topic_for(Stage.ANCHORS) is Topic.INGEST

    # A hint is published when the tick makes a step leasable, and consumed when a worker takes
    # it — so depth is read between the two, not after the wave.
    tiny_sim.scheduler.tick()
    assert tiny_sim.queue.depth(Topic.INGEST.value) > 0
    tiny_sim.runner.wave()
    assert tiny_sim.queue.depth(Topic.INGEST.value) == 0


# --------------------------------------------------------------------------- #
# Technical retries
# --------------------------------------------------------------------------- #


def test_a_transient_stage_failure_retries_with_backoff_then_succeeds(tiny_sim):
    tiny_sim.stage_work.fail_on.add(("ingest", "asset-01"))
    report = tiny_sim.runner.run()

    step = tiny_sim.repo.get_step(sid(Stage.INGEST, "asset-01"))
    assert step.status is StepStatus.SUCCEEDED
    assert step.attempt == 2
    assert report.stopped_because == "complete"


def test_a_permanently_failing_stage_escalates_at_the_attempt_cap(tiny_sim):
    """`docs/01 §7`: 3 attempts then escalate."""
    tiny_sim.stage_work.fail_on.add(("ingest", "asset-01"))
    tiny_sim.stage_work.fail_times = 99
    tiny_sim.runner.run()

    step = tiny_sim.repo.get_step(sid(Stage.INGEST, "asset-01"))
    assert step.status is StepStatus.ESCALATED
    assert step.attempt == step.max_attempts == 3
