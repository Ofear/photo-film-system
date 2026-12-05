"""AC-M1-07: a simulated 402 pauses the job cleanly mid-chain, with no orphaned reservation.

The reference run hit `insufficient_balance_error (1008)` three times, mid-run. With chaining that
is not one lost clip — a mid-chain stop means the rest of the film *cannot be generated at all*
(`docs/06 §5.0`). So the answer is never "fail this step and carry on": reserve up front, and pause
rather than fail dirty.
"""

from __future__ import annotations

from pfs_contracts.domain.enums import FailureKind
from pfs_contracts.fakes import Behaviour
from pfs_orchestrator.graph import step_id
from pfs_orchestrator.ledger import MC, InMemoryCreditLedger, segment_ceiling_mc
from pfs_orchestrator.simulation import build_film_plan, build_simulation
from pfs_orchestrator.state import JobStatus, PauseReason, Stage, StepStatus

JOB = "job-1"


def run_until(sim, predicate, *, max_iter: int = 2000) -> None:
    for _ in range(max_iter):
        if predicate():
            return
        if not sim.runner.wave() and not sim.runner._advance_to_next_deadline():
            break
    assert predicate(), "the condition under test never held"


# --------------------------------------------------------------------------- #
# The provider says 402 mid-chain
# --------------------------------------------------------------------------- #


def test_a_402_mid_chain_pauses_the_job_and_leaves_no_orphaned_reservation(tmp_path):
    plan = build_film_plan(clips=4, segments=1)
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()

    # Clip 1 generates normally; the provider then runs out of balance.
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    sim.model.behaviour = Behaviour.BALANCE_ERROR
    report = sim.runner.run()

    job = sim.repo.get_job(JOB)
    assert job.status is JobStatus.PAUSED
    assert job.pause_reason is PauseReason.BALANCE
    assert job.resume_to is JobStatus.GENERATING
    assert report.stopped_because == "paused"

    assert sim.ledger.open_reservations(JOB) == [], "a paused job must not sit on credits"
    assert sim.ledger.encumbered_mc("tenant-1") == 0


def test_the_work_already_done_is_not_discarded(tmp_path):
    """`docs/01 §4` requirement 3: a mid-run credit exhaustion must not discard completed work."""
    plan = build_film_plan(clips=4, segments=1)
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    sim.model.behaviour = Behaviour.BALANCE_ERROR
    sim.runner.run()

    assert sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01")).status is StepStatus.SUCCEEDED
    assert sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")).status is (
        StepStatus.SUCCEEDED
    )
    assert sim.submitted_clip_ids() == ["clip-01"]
    assert sim.user_charged_mc() == 5000, "one clip generated, one clip charged"


def test_the_rest_of_the_chain_is_not_burned_through(tmp_path):
    """Not "retry each clip until they all 402": every remaining clip must be left untouched."""
    plan = build_film_plan(clips=4, segments=1)
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    sim.model.behaviour = Behaviour.BALANCE_ERROR
    sim.runner.run()

    for clip_id in ("clip-03", "clip-04"):
        step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, clip_id))
        assert step.status is StepStatus.PENDING
        assert step.attempt == 0
    assert sim.submitted_clip_ids() == ["clip-01"]


def test_the_402_step_consumes_no_attempt_and_writes_a_zero_credit_row(tmp_path):
    """Nothing is charged on a 402 (verified in the reference project), so the user's retry budget
    must be untouched — but the attempt is still recorded, or BI loses it (AC-M1-09)."""
    plan = build_film_plan(clips=2, segments=1)
    sim = build_simulation(tmp_path, plan=plan, behaviour=Behaviour.BALANCE_ERROR)
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    assert step.status is StepStatus.PENDING, "it must look exactly like a step that never ran"
    assert step.billable_attempts == 0

    rows = sim.ledger.generations
    assert len(rows) == 1
    assert rows[0].failure_kind is FailureKind.BALANCE
    assert rows[0].credits_mc == 0 and not rows[0].vendor_charged


def test_a_paused_job_leases_nothing_further(tmp_path):
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=2, segments=1), behaviour=Behaviour.BALANCE_ERROR
    )
    sim.start()
    sim.runner.run()

    assert sim.repo.get_job(JOB).status is JobStatus.PAUSED
    assert sim.repo.ready_steps(JOB, now=sim.clock.now()) == []
    assert sim.worker.run_once() is None
    assert sim.scheduler.tick().promoted == []


# --------------------------------------------------------------------------- #
# Resume
# --------------------------------------------------------------------------- #


def test_resuming_after_a_top_up_finishes_the_film_without_redoing_anything(tmp_path):
    plan = build_film_plan(clips=4, segments=1)
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    sim.model.behaviour = Behaviour.BALANCE_ERROR
    sim.runner.run()
    assert sim.repo.get_job(JOB).status is JobStatus.PAUSED

    sim.model.behaviour = Behaviour.SUCCEED
    assert sim.scheduler.resume() is True
    assert sim.repo.get_job(JOB).status is JobStatus.GENERATING
    sim.runner.run()

    assert sim.repo.get_job(JOB).status is JobStatus.COMPLETE
    assert sim.submitted_clip_ids() == ["clip-01", "clip-02", "clip-03", "clip-04"], (
        "clip-01 must not be regenerated on resume"
    )
    assert sim.user_charged_mc() == 4 * 5000
    assert sim.ledger.open_reservations(JOB) == []


def test_resume_re_reserves_the_segment_the_pause_released(tmp_path):
    plan = build_film_plan(clips=2, segments=1)
    sim = build_simulation(tmp_path, plan=plan, behaviour=Behaviour.BALANCE_ERROR)
    sim.start()
    sim.runner.run()
    assert sim.ledger.open_reservations(JOB) == []

    sim.model.behaviour = Behaviour.SUCCEED
    sim.scheduler.resume()
    sim.runner.wave()

    reserve = sim.repo.get_step(step_id(JOB, Stage.RESERVE, "seg-1"))
    assert reserve.output_ref is not None
    assert sim.ledger.reservation(reserve.output_ref).is_open


def test_resuming_a_job_that_is_not_paused_reports_false(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    assert sim.scheduler.resume() is False


# --------------------------------------------------------------------------- #
# We say 402 first: the reservation itself cannot be made
# --------------------------------------------------------------------------- #


def test_a_segment_that_cannot_be_reserved_pauses_instead_of_generating(tmp_path):
    """`docs/06 §5.0`: "a job that can't reserve PAUSES instead of failing mid-chain"."""
    plan = build_film_plan(clips=6, segments=2)
    ledger = InMemoryCreditLedger()
    # Enough for the first segment's ceiling and not a credit more.
    first_ceiling = segment_ceiling_mc(
        plan.segments[0], build_simulation(tmp_path, plan=plan).model.caps, plan.retry_budget
    )
    ledger.grant(plan.tenant_id, first_ceiling)

    sim = build_simulation(tmp_path / "run", plan=plan, ledger=ledger, grant_mc=0)
    sim.start()
    sim.runner.run()

    job = sim.repo.get_job(JOB)
    assert job.status is JobStatus.PAUSED
    assert job.pause_reason is PauseReason.BALANCE
    assert "cannot reserve" in job.pause_detail

    # Nothing about the failed reservation is charged, and the shortfall is on the step for the UI.
    failed = [
        s
        for s in sim.repo.steps(JOB)
        if s.stage is Stage.RESERVE and s.error and "shortfall_mc" in s.error
    ]
    assert failed and failed[0].error is not None
    assert failed[0].error["shortfall_mc"] > 0


def test_a_second_job_cannot_spend_what_the_first_reserved(tmp_path):
    """The oversell guard: generation authorises against AVAILABLE, never settled."""
    plan_a = build_film_plan(clips=3, segments=1, job_id="job-a")
    plan_b = build_film_plan(clips=3, segments=1, job_id="job-b")
    ledger = InMemoryCreditLedger()
    # One segment ceiling is 3 clips x 5s x 1 credit/s x 2 attempts = 30 credits. Fund one
    # and a half of them, so the first job reserves and the second cannot.
    ledger.grant("tenant-1", 45 * MC)

    first = build_simulation(tmp_path / "a", plan=plan_a, ledger=ledger, grant_mc=0)
    first.start()
    run_until(
        first,
        lambda: first.repo.get_step(step_id("job-a", Stage.RESERVE, "seg-1")).status
        is StepStatus.SUCCEEDED,
    )

    second = build_simulation(tmp_path / "b", plan=plan_b, ledger=ledger, grant_mc=0)
    second.start()
    second.runner.run()

    assert second.repo.get_job("job-b").status is JobStatus.PAUSED
    assert second.submitted_clip_ids() == []
