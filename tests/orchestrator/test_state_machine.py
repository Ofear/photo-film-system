"""The `job` and `job_step` state machines of `docs/03 §3`."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import TaskStatus
from pfs_orchestrator.state import (
    GATE_STAGES,
    JOB_TRANSITIONS,
    STAGE_SCOPE,
    STEP_TRANSITIONS,
    IllegalTransition,
    Job,
    JobStatus,
    JobStep,
    PauseReason,
    Stage,
    StepStatus,
)


def a_step(**kwargs: object) -> JobStep:
    defaults = {"id": "s1", "job_id": "job-1", "stage": Stage.GENERATE, "item_key": "clip-01"}
    return JobStep(**{**defaults, **kwargs})  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Step transitions
# --------------------------------------------------------------------------- #


def test_every_step_status_has_a_transition_entry():
    assert set(STEP_TRANSITIONS) == set(StepStatus)


def test_documented_happy_path():
    step = a_step()
    for target in (StepStatus.READY, StepStatus.RUNNING, StepStatus.SUCCEEDED):
        step.transition_to(target, now=1.0)
    assert step.status is StepStatus.SUCCEEDED
    assert step.is_terminal


def test_succeeded_is_terminal_with_no_way_back():
    """A row that recorded a spend must never be resurrected — the ledger stops being able to
    say what was paid for. A retry is a new step (`graph.clip_key`)."""
    assert STEP_TRANSITIONS[StepStatus.SUCCEEDED] == frozenset()
    step = a_step(status=StepStatus.SUCCEEDED)
    for target in StepStatus:
        assert not step.can_transition_to(target)


def test_illegal_transition_raises_and_names_the_step():
    step = a_step(status=StepStatus.PENDING)
    with pytest.raises(IllegalTransition) as exc:
        step.transition_to(StepStatus.SUCCEEDED, now=0.0)
    assert "generate/clip-01" in str(exc.value)
    assert step.status is StepStatus.PENDING  # nothing changed


def test_running_can_return_to_ready_for_delayed_re_enqueue():
    """A poll is a step that sets `not_before` and returns to `ready` (`docs/03 §3`)."""
    step = a_step(status=StepStatus.RUNNING)
    step.transition_to(StepStatus.READY, now=5.0)
    assert step.status is StepStatus.READY


def test_running_can_return_to_pending_when_the_job_pauses():
    """A 402 spends nothing, so the step must look exactly like one that never ran."""
    step = a_step(status=StepStatus.RUNNING)
    step.transition_to(StepStatus.PENDING, now=5.0)
    assert step.status is StepStatus.PENDING


def test_escalated_can_return_to_ready_when_the_user_picks_an_option():
    step = a_step(status=StepStatus.ESCALATED)
    step.transition_to(StepStatus.READY, now=1.0)
    assert step.status is StepStatus.READY


def test_gate_stages_are_only_the_two_gates():
    assert sorted(GATE_STAGES) == [Stage.GATE_A, Stage.GATE_B]


def test_every_stage_declares_a_scope():
    assert set(STAGE_SCOPE) == set(Stage)


# --------------------------------------------------------------------------- #
# Attempts: the user's budget is not the technical one
# --------------------------------------------------------------------------- #


def test_billable_attempts_is_a_separate_counter_from_attempt():
    """`docs/06 §5.2`: the vendor charges for neither a 402 nor an API error, so neither may
    consume the retry budget the user approved at Gate B."""
    step = a_step(max_attempts=3)
    step.attempt = 3
    assert step.retries_exhausted
    assert step.billable_attempts == 0


def test_resubmissions_are_tracked_apart_from_both():
    step = a_step()
    step.resubmissions = 2
    assert (step.attempt, step.billable_attempts, step.resubmissions) == (0, 0, 2)


# --------------------------------------------------------------------------- #
# Stall detection depends on updated_at_external CHANGING
# --------------------------------------------------------------------------- #


def test_progress_is_a_changed_timestamp_not_a_status():
    """The 47-minute task reported `running` throughout and never moved its timestamp."""
    step = a_step()
    assert step.observe_external(TaskStatus.RUNNING, "t1", now=10.0) is True
    assert step.external_unchanged_since == 10.0

    assert step.observe_external(TaskStatus.RUNNING, "t1", now=70.0) is False
    assert step.external_unchanged_since == 10.0  # the clock did NOT reset
    assert step.stalled_for(now=70.0) == 60.0

    assert step.observe_external(TaskStatus.RUNNING, "t2", now=100.0) is True
    assert step.stalled_for(now=100.0) == 0.0


def test_stall_is_measured_from_the_last_change_not_from_submission():
    """A task that progresses for a while and then freezes is stalled; a threshold measured
    from submission would miss it."""
    step = a_step()
    step.observe_external(TaskStatus.RUNNING, "t1", now=0.0)
    step.observe_external(TaskStatus.RUNNING, "t2", now=1200.0)
    assert step.stalled_for(now=1300.0) == 100.0


# --------------------------------------------------------------------------- #
# Leases
# --------------------------------------------------------------------------- #


def test_lease_is_held_only_until_it_expires():
    step = a_step(lease_owner="w1", lease_expires_at=100.0)
    assert step.lease_held_at(99.0)
    assert not step.lease_held_at(100.0)


def test_unleased_step_is_never_held():
    assert not a_step(lease_expires_at=1e9).lease_held_at(0.0)


# --------------------------------------------------------------------------- #
# Job transitions
# --------------------------------------------------------------------------- #


def test_every_job_status_has_a_transition_entry():
    assert set(JOB_TRANSITIONS) == set(JobStatus)


def test_documented_job_route_including_both_planning_passes():
    job = Job(id="job-1", tenant_id="t")
    route = [
        JobStatus.PLANNING,
        JobStatus.AWAITING_GATE_A,
        JobStatus.PLANNING,
        JobStatus.AWAITING_GATE_B,
        JobStatus.GENERATING,
        JobStatus.ASSEMBLING,
        JobStatus.DELIVERING,
        JobStatus.COMPLETE,
    ]
    for target in route:
        job.transition_to(target, now=0.0)
    assert job.status is JobStatus.COMPLETE
    assert JOB_TRANSITIONS[JobStatus.COMPLETE] == frozenset()


def test_pause_records_where_to_come_back_to():
    job = Job(id="job-1", tenant_id="t", status=JobStatus.GENERATING)
    job.pause(PauseReason.BALANCE, "short 4000 mc", now=5.0)
    assert job.status is JobStatus.PAUSED
    assert job.resume_to is JobStatus.GENERATING
    assert job.pause_reason is PauseReason.BALANCE

    job.resume(now=9.0)
    assert job.status is JobStatus.GENERATING
    assert (job.resume_to, job.pause_reason, job.pause_detail) == (None, None, "")


def test_resuming_a_job_that_is_not_paused_is_refused():
    job = Job(id="job-1", tenant_id="t", status=JobStatus.GENERATING)
    with pytest.raises(IllegalTransition, match="not paused"):
        job.resume(now=0.0)


def test_generating_cannot_skip_straight_to_complete():
    job = Job(id="job-1", tenant_id="t", status=JobStatus.GENERATING)
    assert not job.can_transition_to(JobStatus.COMPLETE)


def test_a_paused_job_can_always_be_cancelled_or_resumed_but_never_completed():
    allowed = JOB_TRANSITIONS[JobStatus.PAUSED]
    assert JobStatus.CANCELLED in allowed
    assert JobStatus.GENERATING in allowed
    assert JobStatus.COMPLETE not in allowed
