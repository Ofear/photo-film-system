"""AC-M1-06: a worker killed mid-run resumes with ZERO duplicated work and ZERO duplicated spend.

`docs/01 §4` requirement 3: steps last minutes to hours, so a network drop or a restart must not
discard completed work. The dangerous case is narrow and specific — a generation step found
`running` after a restart. If it already has an `external_task_id`, the money is spent and the
task is alive: poll it. Resubmitting there is the mistake that charges a user twice, and it is the
one this module exists to pin down.
"""

from __future__ import annotations

from pfs_orchestrator.graph import step_id
from pfs_orchestrator.simulation import build_film_plan, build_simulation
from pfs_orchestrator.state import Stage, StepStatus
from pfs_orchestrator.worker import Worker

JOB = "job-1"


def run_until(sim, predicate, *, max_iter: int = 2000) -> None:
    for _ in range(max_iter):
        if predicate():
            return
        if not sim.runner.wave() and not sim.runner._advance_to_next_deadline():
            break
    assert predicate(), "the condition under test never held"


def advance_to_ready_generate(sim, clip_id: str) -> str:
    """Drive the film until `clip_id`'s generation step is leasable, and no further.

    A `Runner` wave leases and runs everything a tick made ready, so it would submit the clip
    itself. Stopping once the step's own dependencies are satisfied and then ticking once leaves
    the step READY and untouched, which is what these tests need to lease it by hand.
    """
    segment = sim.plan.segment_of(clip_id)
    upstream = (
        step_id(JOB, Stage.COMPILE, clip_id),
        step_id(JOB, Stage.RESERVE, segment.segment_id),
    )
    run_until(
        sim,
        lambda: all(
            sim.repo.get_step(dep).status is StepStatus.SUCCEEDED for dep in upstream
        ),
    )
    sim.scheduler.tick()
    gen_id = step_id(JOB, Stage.GENERATE, clip_id)
    assert sim.repo.get_step(gen_id).status is StepStatus.READY
    return gen_id


def lease_and_run_generate(sim, clip_id: str, owner: str) -> Worker:
    """Advance to the point where `clip_id`'s generation has been submitted, holding its lease."""
    gen_id = advance_to_ready_generate(sim, clip_id)

    worker = Worker(sim.rt, sim.scheduler, owner)
    leased = worker.lease(gen_id)
    assert leased is not None
    from pfs_orchestrator.handlers import handle_generate

    outcome = handle_generate(sim.rt, leased)
    assert outcome.output_ref is not None  # the submit landed
    return worker


# --------------------------------------------------------------------------- #
# The dangerous case: killed after submit()
# --------------------------------------------------------------------------- #


def test_a_worker_killed_after_submit_polls_the_task_instead_of_resubmitting(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    worker = lease_and_run_generate(sim, "clip-01", "doomed")
    worker.crash()  # the outcome was never applied; the step is RUNNING with a live lease

    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    assert step.status is StepStatus.RUNNING
    assert step.external_task_id is not None
    assert step.submit_intent is None
    assert sim.submitted_clip_ids() == ["clip-01"]

    reclaimed = sim.scheduler.recover(owner="doomed")
    assert reclaimed == [step.id]

    recovered = sim.repo.get_step(step.id)
    assert recovered.status is StepStatus.SUCCEEDED
    assert recovered.output_ref == recovered.external_task_id
    assert not recovered.absorbed

    sim.runner.run()
    assert sim.submitted_clip_ids().count("clip-01") == 1, (
        "the recovered clip must not be generated twice"
    )
    assert sim.submitted_clip_ids() == ["clip-01", "clip-02"]
    assert [g.clip_id for g in sim.ledger.generations if g.credits_mc] == ["clip-01", "clip-02"]
    assert sim.repo.get_job(JOB).status.value == "complete"


def test_the_recovered_task_is_the_same_one_the_dead_worker_submitted(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    worker = lease_and_run_generate(sim, "clip-01", "doomed")
    submitted_id = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01")).external_task_id
    worker.crash()

    sim.scheduler.recover(owner="doomed")
    sim.runner.run()

    poll = sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01"))
    assert poll.external_task_id == submitted_id


# --------------------------------------------------------------------------- #
# The ambiguous case: killed INSIDE the submit window
# --------------------------------------------------------------------------- #


def test_a_worker_killed_inside_the_submit_window_absorbs_the_possible_duplicate(tmp_path):
    """We have no task reference and cannot know whether the provider accepted the request. Same
    shape as the stall race on an uncancellable task, so the same answer: resubmit and absorb.
    Billing the user twice for a clip our crash generated twice is indefensible
    (`CLAUDE.md` rule 7)."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()

    gen_id = advance_to_ready_generate(sim, "clip-01")
    worker = Worker(sim.rt, sim.scheduler, "doomed")
    leased = worker.lease(gen_id)
    assert leased is not None
    # Exactly the window: intent persisted, provider call not yet returned.
    leased.input_hash = "key-under-test"
    leased.submit_intent = "key-under-test"
    sim.repo.save_step(leased)
    worker.crash()

    sim.scheduler.recover(owner="doomed")
    recovered = sim.repo.get_step(gen_id)
    assert recovered.status is StepStatus.READY
    assert recovered.absorbed is True
    assert recovered.submit_intent is None

    absorbed = [g for g in sim.ledger.generations if g.absorbed]
    assert len(absorbed) == 1
    assert absorbed[0].credits_mc == 0 and absorbed[0].vendor_charged

    sim.runner.run()
    assert sim.repo.get_job(JOB).status.value == "complete"
    assert sim.user_charged_mc() == 5000, "the user pays for exactly one generation"


# --------------------------------------------------------------------------- #
# Everything else is idempotent
# --------------------------------------------------------------------------- #


def test_a_deterministic_stage_is_simply_re_queued(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    ingest = step_id(JOB, Stage.INGEST, "asset-01")
    worker = Worker(sim.rt, sim.scheduler, "doomed")
    assert worker.lease(ingest) is not None
    worker.crash()

    sim.scheduler.recover(owner="doomed")
    step = sim.repo.get_step(ingest)
    assert step.status is StepStatus.READY
    assert step.lease_owner is None

    sim.runner.run()
    assert sim.repo.get_job(JOB).status.value == "complete"


def test_completed_work_survives_a_restart_of_the_whole_process(tmp_path):
    """The point of step-level state: the repository is the only thing that has to survive."""
    plan = build_film_plan(clips=6, segments=2)
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    done_before = {s.id for s in sim.repo.steps(JOB) if s.status is StepStatus.SUCCEEDED}
    submits_before = len(sim.model.submitted)

    # A brand new process: same store, same ledger, same cache. Nothing in memory carries over.
    restarted = build_simulation(
        tmp_path,
        plan=plan,
        repo=sim.repo,
        ledger=sim.ledger,
        cache=sim.cache,
        specs=sim.specs,
    )
    restarted.scheduler.recover()
    restarted.start()
    restarted.runner.run()

    done_after = {s.id for s in restarted.repo.steps(JOB) if s.status is StepStatus.SUCCEEDED}
    assert done_before <= done_after, "a restart must not undo completed steps"
    assert restarted.repo.get_job(JOB).status.value == "complete"
    # The already-generated clips are not regenerated: the new process submits only what is left.
    assert len(restarted.model.submitted) == 6 - submits_before


def test_a_repeated_reserve_adopts_the_existing_reservation(tmp_path):
    """A crashed reserve step must not encumber the tenant's credits twice for one segment."""
    from pfs_orchestrator.handlers import handle_reserve

    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    reserve_id = step_id(JOB, Stage.RESERVE, "seg-1")
    run_until(sim, lambda: sim.repo.get_step(reserve_id).status is StepStatus.SUCCEEDED)

    first = sim.repo.get_step(reserve_id).output_ref
    encumbered = sim.ledger.encumbered_mc("tenant-1")

    again = handle_reserve(sim.rt, sim.repo.get_step(reserve_id))
    assert again.output_ref == first
    assert sim.ledger.encumbered_mc("tenant-1") == encumbered
    assert len(sim.ledger.open_reservations(JOB)) == 1
