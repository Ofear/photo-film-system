"""`OrchestratorJobLauncher`: an API launch that really generates a film.

The fake it replaces "records launches instead of running them", so the assertions here are about
the difference: after `launch`, clips have been submitted, a film has been assembled and credits
have moved.

The same four fakes as `test_runtime.py`, for the same four reasons — `VideoModel` because
generation is the paid action, encoder/assembler and `QCJudge` because a fake video is not
decodable, and `ManualClock` so a poll's ten seconds cost no wall clock.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pfs_api.identity import TenantScope
from pfs_api.records import (
    EscalationDecision,
    EscalationResolution,
    LaunchRequest,
)
from pfs_api.repositories import JobLauncher
from pfs_contracts.fakes import Behaviour, FakeEncoder, FakeVideoModel
from pfs_orchestrator.clock import ManualClock
from pfs_orchestrator.ledger import InMemoryCreditLedger
from pfs_orchestrator.ports import FakeQCJudge
from pfs_orchestrator.repository import InMemoryStepRepository
from pfs_orchestrator.state import JobStatus, StepStatus
from pfs_pipeline import (
    EscalationUnsupported,
    OrchestratorJobLauncher,
    PipelineRuntimes,
    UnknownJob,
    build_runtime,
)

TENANT = "tenant-1"
PROJECT = "project-1"
JOB = "job-abc123"
GRANT_MC = 5_000_000


def _request(**overrides) -> LaunchRequest:
    fields = {
        "job_id": JOB,
        "tenant_id": TENANT,
        "project_id": PROJECT,
        "draft": True,
        "retry_budget_per_clip": 2,
        "ceiling_credits": 900,
        "reservation_id": "res-1",
    }
    fields.update(overrides)
    return LaunchRequest(**fields)


def _builder():
    """`build_runtime` with the four fakes, sharing one `ManualClock` across the run."""
    clock = ManualClock()

    def build(bound, request):
        ledger = InMemoryCreditLedger()
        ledger.grant(request.tenant_id, GRANT_MC, now=clock.now(), note="test grant")
        encoder = FakeEncoder()
        return build_runtime(
            bound,
            model=FakeVideoModel(behaviour=Behaviour.SUCCEED, polls_until_done=2),
            repo=InMemoryStepRepository(),
            ledger=ledger,
            clock=clock,
            encoder=encoder,
            film_assembler=encoder,
            qc=FakeQCJudge(),
        )

    return build


@pytest.fixture
def launcher(pipeline):
    """A launcher whose runtime builder is the real `build_runtime`."""
    runtimes = PipelineRuntimes(build=_builder())
    runtimes.remember(TENANT, PROJECT, pipeline)
    return OrchestratorJobLauncher(runtimes=runtimes)


def test_it_satisfies_the_port_the_api_declares(launcher) -> None:
    assert isinstance(launcher, JobLauncher)


def test_a_launch_generates_the_film_rather_than_recording_the_request(launcher) -> None:
    """The whole point of Job 2. `RecordingJobLauncher` appends to a list; this runs a film."""
    launcher.launch(_request())
    runtime, _ = launcher.live[JOB]

    assert runtime.repo.get_job(JOB).status is JobStatus.COMPLETE
    assert len(runtime.model.submitted) == len(runtime.plan.clips)
    assert runtime.encoder.assembled, "no film was assembled"
    assert sum(g.credits_mc for g in runtime.ledger.generations) > 0, "nothing was charged"
    assert launcher.stalled_steps(JOB) == []


def test_the_steps_are_addressable_under_the_job_id_the_api_minted(launcher) -> None:
    """Step ids are `job:stage:item_key`. A runtime built under `build_pipeline`'s placeholder job
    id would generate a real film that `GET /jobs/{id}` could never find a single step of."""
    launcher.launch(_request())
    report = launcher.report(JOB)
    assert report, "the job has no steps"
    assert all(step_id.startswith(f"{JOB}:") for step_id in report), sorted(report)[:3]
    assert set(report.values()) == {StepStatus.SUCCEEDED.value}


def test_the_gate_b_retry_budget_reaches_the_plan(launcher) -> None:
    """The budget the user approved is what the reservation is priced to and what the repair
    ladder stops at. A runtime built with a different number would reserve money nobody approved
    or stop short of the attempts they paid for (`docs/06 §5.2`)."""
    launcher.launch(_request(retry_budget_per_clip=3))
    runtime, _ = launcher.live[JOB]
    assert runtime.plan.retry_budget == 3


def test_a_plan_for_another_job_is_refused(pipeline) -> None:
    """A runtime source that ignored the request's job id would silently generate a film under
    another key. Checked because it is the one mistake that produces a *working* film nobody can
    see."""

    def build(bound, request):
        from pfs_pipeline import rebind_job

        # Deliberately wrong: rebind to some other job.
        return build_runtime(
            rebind_job(bound, job_id="job-somewhere-else", tenant_id=request.tenant_id),
            model=FakeVideoModel(),
            repo=InMemoryStepRepository(),
            ledger=InMemoryCreditLedger(),
            encoder=FakeEncoder(),
            clock=ManualClock(),
        )

    runtimes = PipelineRuntimes(build=build)
    runtimes.remember(TENANT, PROJECT, pipeline)
    launcher = OrchestratorJobLauncher(runtimes=runtimes)
    with pytest.raises(ValueError, match="step ids are derived from the job id"):
        launcher.launch(_request())


def test_cancelling_a_job_in_flight_marks_it_cancelled(pipeline) -> None:
    """A cancelled job must stop being runnable, or a worker takes another step of a film nobody
    is waiting for -- and every one of those steps after GENERATE is the user's money.

    Driven with a no-op driver so the job is genuinely mid-flight: the graph exists and nothing has
    run. Cancelling a film that already finished is a different case, below.
    """
    runtimes = PipelineRuntimes(build=_builder())
    runtimes.remember(TENANT, PROJECT, pipeline)
    launcher = OrchestratorJobLauncher(runtimes=runtimes, driver=lambda rt, scheduler: None)

    launcher.launch(_request())
    runtime, _ = launcher.live[JOB]
    assert runtime.repo.get_job(JOB).status is not JobStatus.CANCELLED

    launcher.cancel(TenantScope(tenant_id=TENANT), JOB)
    assert runtime.repo.get_job(JOB).status is JobStatus.CANCELLED
    assert not runtime.model.submitted, "the no-op driver generated something"


def test_cancelling_a_finished_film_does_not_reopen_it(launcher) -> None:
    """`COMPLETE` is terminal, and credits are deliberately untouched: `DELETE /jobs/{jobId}`
    released the open reservations before calling, so a second release from here would be a
    double release."""
    launcher.launch(_request())
    runtime, _ = launcher.live[JOB]
    entries_before = len(runtime.ledger.entries)

    launcher.cancel(TenantScope(tenant_id=TENANT), JOB)
    assert runtime.repo.get_job(JOB).status is JobStatus.COMPLETE
    assert len(runtime.ledger.entries) == entries_before, "cancel touched the ledger"


def test_cancelling_a_job_this_process_never_launched_is_recorded(launcher) -> None:
    """In this build the step repository is in-memory and per-process, so a job absent from `live`
    has no steps here to stop. It is recorded rather than raised — and this stops being sound the
    moment the repository is durable, which is stated on the method."""
    launcher.cancel(TenantScope(tenant_id=TENANT), "job-from-another-process")
    assert launcher.unknown_cancels == [(TENANT, "job-from-another-process")]


def test_a_regeneration_with_a_new_device_family_is_refused(launcher) -> None:
    """A different family needs a new `TransitionSpec` for that join, and only the planner may
    author one. Answering it here would be this package writing a spec S4 owns."""
    launcher.launch(_request())
    with pytest.raises(ValueError, match="only the planner may author"):
        launcher.launch(_request(clip_id="clip-01", device_family="object_occlusion"))


def test_a_regeneration_of_a_finished_job_is_refused(launcher) -> None:
    """`COMPLETE` is terminal in the job state machine with no outgoing edge, deliberately.
    Re-opening it from here would be this package overruling `docs/03 §3`."""
    launcher.launch(_request())
    with pytest.raises(ValueError, match="no edge out of it"):
        launcher.launch(_request(clip_id="clip-01"))


def test_a_regeneration_of_an_unknown_job_says_so(launcher) -> None:
    with pytest.raises(UnknownJob, match="not launched by this launcher"):
        launcher.launch(_request(job_id="job-nope", clip_id="clip-01"))


def test_an_escalation_decision_is_refused_and_kept(launcher) -> None:
    """The orchestrator has no path for either decision, so this refuses rather than looking wired.

    `accept_as_is` cannot work: an escalated QC step's only outgoing edge is back to `ready`, which
    re-judges the same file, and the decision's own contract forbids rewriting the verdict to
    `pass`. `drop_clip` cannot work: assembly requires an accepted take for every planned clip, on
    purpose. Filed as `docs/ccr/orchestrator-cannot-apply-an-escalation-decision.md`. The decision
    is recorded first, so what a human decided is not lost with the exception.
    """
    resolution = EscalationResolution(
        id="esr-1",
        tenant_id=TENANT,
        job_id=JOB,
        clip_id="clip-01",
        decision=EscalationDecision.ACCEPT_AS_IS,
        actor="usr-1",
        at=datetime(2026, 8, 20, tzinfo=UTC),
        justification="looks right to me",
    )
    with pytest.raises(EscalationUnsupported, match="no path to apply it"):
        launcher.resolve_escalation(resolution)
    assert launcher.resolutions == [resolution]
