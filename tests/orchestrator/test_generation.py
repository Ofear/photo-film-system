"""Generation: the accepted-output cache, the QC repair ladder, fetch-not-regenerate, stalls."""

from __future__ import annotations

from pfs_contracts.domain.enums import FailureKind, QCVerdict, Severity, TaskStatus
from pfs_contracts.domain.values import QCMetric, QCReport, TaskState
from pfs_contracts.fakes import Behaviour, FakeVideoModel
from pfs_orchestrator.graph import step_id
from pfs_orchestrator.handlers import MAX_RESUBMISSIONS
from pfs_orchestrator.ports import FakeQCJudge, qc_pass, qc_reject
from pfs_orchestrator.repository import OutputCache
from pfs_orchestrator.simulation import build_film_plan, build_simulation
from pfs_orchestrator.stall import StallPolicy
from pfs_orchestrator.state import Stage, StepStatus

JOB = "job-1"


def gen(item_key: str) -> str:
    return step_id(JOB, Stage.GENERATE, item_key)


def run_until(sim, predicate, *, max_iter: int = 500) -> None:
    """Drive the runner until `predicate` holds, advancing the clock over any `not_before`.

    A bare `wave()` loop spins forever the moment a step defers with a backoff, because
    `_advance_to_next_deadline` is the only thing that moves time.
    """
    for _ in range(max_iter):
        if predicate():
            return
        if not sim.runner.wave() and not sim.runner._advance_to_next_deadline():
            break
    assert predicate(), "the condition under test never held"


# --------------------------------------------------------------------------- #
# The accepted-output cache (docs/01 §5)
# --------------------------------------------------------------------------- #


def test_only_an_accepted_take_is_cached(tmp_path):
    """Generation is non-deterministic, so caching a rejected take would serve it straight back
    to the repair loop. Nothing is written when GENERATE succeeds — only when QC passes."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()

    run_until(sim, lambda: sim.repo.get_step(gen("clip-01")).status is StepStatus.SUCCEEDED)
    assert len(sim.cache) == 0, "cached at submit time, before QC had any opinion"

    sim.runner.run()
    assert len(sim.cache) == 1


def test_a_qc_rejected_take_is_never_cached(tmp_path):
    qc = FakeQCJudge(
        script={
            "clip-01": [
                qc_reject(
                    "clip-01", rules=("V5",), reason="the last 2.7 seconds are frozen"
                ),
                qc_pass("clip-01"),
            ]
        }
    )
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1), qc=qc)
    sim.start()
    sim.runner.run()

    accepted = sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01#2")).output_ref
    assert list(sim.cache._entries.values()) == [accepted]


def test_re_running_the_same_job_reuses_accepted_takes_and_spends_nothing(tmp_path):
    """`docs/01 §5`: a cache hit on an accepted generation is correct and free. This is what
    makes iterating on a real project affordable."""
    plan = build_film_plan(clips=3, segments=1)
    cache = OutputCache()

    first = build_simulation(tmp_path, plan=plan, cache=cache)
    first.start()
    first.runner.run()
    assert len(first.model.submitted) == 3

    second = build_simulation(tmp_path / "rerun", plan=plan, cache=cache)
    second.start()
    second.runner.run()

    assert second.model.submitted == [], "a re-run must not re-spend on accepted clips"
    assert second.ledger.generations == ()
    assert second.repo.get_job(JOB).status.value == "complete"


def test_a_new_prompt_compiler_version_is_a_cache_miss(tmp_path):
    """`CONFIG_VERSION` covers this section's code. The prompt is S5's output, so the compiler's
    version has to be in the key too — otherwise a compiler improvement serves back takes produced
    by the prompt it replaced."""
    plan = build_film_plan(clips=1, segments=1)
    cache = OutputCache()

    first = build_simulation(tmp_path / "v1", plan=plan, cache=cache)
    first.rt.prompt_compiler_version = "h3-keyframe@1"
    first.start()
    first.runner.run()
    assert len(first.model.submitted) == 1

    same = build_simulation(tmp_path / "v1b", plan=plan, cache=cache)
    same.rt.prompt_compiler_version = "h3-keyframe@1"
    same.start()
    same.runner.run()
    assert same.model.submitted == [], "an unchanged compiler must still hit the cache"

    newer = build_simulation(tmp_path / "v2", plan=plan, cache=cache)
    newer.rt.prompt_compiler_version = "h3-keyframe@2"
    newer.start()
    newer.runner.run()
    assert len(newer.model.submitted) == 1, "a recompiled prompt is a different generation"


def test_a_cache_hit_skips_the_poll_and_the_fetch(tmp_path):
    plan = build_film_plan(clips=1, segments=1)
    cache = OutputCache()
    build_first = build_simulation(tmp_path, plan=plan, cache=cache)
    build_first.start()
    build_first.runner.run()

    second = build_simulation(tmp_path / "rerun", plan=plan, cache=cache)
    second.start()
    second.runner.run()

    for stage in (Stage.POLL, Stage.FETCH):
        step = second.repo.get_step(step_id(JOB, stage, "clip-01"))
        assert step.status is StepStatus.SUCCEEDED
        assert step.external_task_id is None


# --------------------------------------------------------------------------- #
# The QC repair ladder
# --------------------------------------------------------------------------- #


def test_a_rejected_clip_gets_a_new_attempt_cycle_not_a_reset_step(tmp_path):
    qc = FakeQCJudge(
        script={"clip-01": [qc_reject("clip-01", rules=("V5",)), qc_pass("clip-01")]}
    )
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1), qc=qc)
    sim.start()
    sim.runner.run()

    attempt_1 = sim.repo.get_step(gen("clip-01"))
    attempt_2 = sim.repo.get_step(gen("clip-01#2"))
    assert attempt_1.status is StepStatus.SUCCEEDED  # its spend stays on record
    assert attempt_2.status is StepStatus.SUCCEEDED
    assert attempt_2.repairs == ("V5",)
    assert attempt_1.input_hash != attempt_2.input_hash


def test_the_chain_frame_waits_for_the_accepted_attempt_not_the_rejected_one(tmp_path):
    """Rewiring: whatever waited on QC(clip#1) must wait on QC(clip#2), or the next clip chains
    off a take QC rejected."""
    qc = FakeQCJudge(
        script={"clip-01": [qc_reject("clip-01", rules=("V3",)), qc_pass("clip-01")]}
    )
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1), qc=qc)
    sim.start()
    sim.runner.run()

    chain = sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01"))
    assert chain.depends_on == (step_id(JOB, Stage.QC, "clip-01#2"),)
    assert chain.status is StepStatus.SUCCEEDED


def test_the_segments_release_also_follows_the_accepted_attempt(tmp_path):
    qc = FakeQCJudge(
        script={"clip-01": [qc_reject("clip-01", rules=("V3",)), qc_pass("clip-01")]}
    )
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1), qc=qc)
    sim.start()
    sim.runner.run()

    release = sim.repo.get_step(step_id(JOB, Stage.RELEASE, "seg-1"))
    assert release.depends_on == (step_id(JOB, Stage.QC, "clip-01#2"),)
    assert sim.ledger.open_reservations(JOB) == []


def test_both_attempts_are_billed_because_the_meter_counts_attempts(tmp_path):
    """`docs/06 §5.1`: a credit buys a second of GENERATED video, QC-rejected attempts
    included. That is the risk the user is buying."""
    qc = FakeQCJudge(
        script={"clip-01": [qc_reject("clip-01", rules=("V5",)), qc_pass("clip-01")]}
    )
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1), qc=qc)
    sim.start()
    sim.runner.run()

    charged = [g for g in sim.ledger.generations if g.credits_mc]
    assert len(charged) == 2
    assert {g.mutation_token for g in charged} == {"a1", "a2+V5"}


def test_the_retry_budget_is_a_hard_cap_that_escalates_with_the_measurement(tmp_path):
    """`docs/06 §5.2` ①: hitting the cap escalates to the user — it never silently continues,
    and never silently ships."""
    qc = FakeQCJudge(
        script={
            "clip-01": [
                qc_reject(
                    "clip-01", rules=("V5",), reason="the last 2.7 seconds are frozen"
                ),
                qc_reject("clip-01", rules=("V5",), reason="still frozen"),
                qc_reject("clip-01", rules=("V5",), reason="and again"),
            ]
        }
    )
    plan = build_film_plan(clips=1, segments=1, retry_budget=2)
    sim = build_simulation(tmp_path, plan=plan, qc=qc)
    sim.start()
    sim.runner.run()

    final = sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01#2"))
    assert final.status is StepStatus.ESCALATED
    assert final.error is not None
    # Everything docs/04 §5 requires the escalation to carry, passed through from the report
    # rather than re-derived: the measurement in plain language, and the contact sheet.
    assert final.error["reasons"] == ["still frozen"]
    assert final.error["contact_sheet"] == "qc/clip-01/contact.jpg"
    assert final.error["rules"] == ["V5"]
    assert len(sim.model.submitted) == 2, "the cap must stop exactly at the approved budget"
    assert gen("clip-01#3") not in {s.id for s in sim.repo.steps(JOB)}


def test_a_blocking_report_escalates_even_within_the_retry_budget(tmp_path):
    """Severity is ranked, not counted. A BLOCKING verdict is not something a retry can fix, so
    the budget is irrelevant — and a blocking clip must never silently ship."""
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
    plan = build_film_plan(clips=1, segments=1, retry_budget=3)
    sim = build_simulation(tmp_path, plan=plan, qc=qc)
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01"))
    assert step.status is StepStatus.ESCALATED
    assert step.error is not None
    assert step.error["severity"] == Severity.BLOCKING.value
    assert step.error["shippable"] is False
    assert len(sim.model.submitted) == 1, "an unrepairable verdict must not spend a retry"


def test_a_suppressed_metric_does_not_read_as_a_defect(tmp_path):
    """An end card's frozen tail is CORRECT (`docs/01 §8`). A suppressed metric is not a passing
    metric, but it must not reach the escalation screen as though it were a flaw."""
    report = QCReport(
        clip_id="clip-23",
        verdict=QCVerdict.ESCALATE,
        metrics=(
            QCMetric(
                name="frozen_samples",
                value=1.0,
                passed=False,
                severity=Severity.BLOCKING,
                reason="frozen tail",
                suppressed=True,
            ),
            QCMetric(
                name="join_distance",
                value=9.0,
                passed=False,
                severity=Severity.DEGRADING,
                reason="join is 9.0, over 4.0",
            ),
        ),
    )
    qc = FakeQCJudge(script={"clip-01": [report]})
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1), qc=qc)
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01"))
    assert step.error is not None
    assert step.error["reasons"] == ["join is 9.0, over 4.0"]
    assert step.error["severity"] == Severity.DEGRADING.value


# --------------------------------------------------------------------------- #
# Download hangs: re-fetch, never regenerate
# --------------------------------------------------------------------------- #


def test_a_hung_download_is_re_fetched_and_never_regenerated(tmp_path):
    """`docs/01 §7`: a reference download hung forever at exactly 262144 bytes while the task
    had ALREADY SUCCEEDED. Regenerating would charge the user twice for a video that exists."""
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=1, segments=1), behaviour=Behaviour.DOWNLOAD_HANG
    )
    sim.start()
    run_until(
        sim, lambda: sim.repo.get_step(step_id(JOB, Stage.FETCH, "clip-01")).error is not None
    )

    fetch = sim.repo.get_step(step_id(JOB, Stage.FETCH, "clip-01"))
    assert fetch.error is not None
    assert fetch.error["failure_kind"] == FailureKind.DOWNLOAD.value

    sim.model.behaviour = Behaviour.SUCCEED  # the network recovers
    sim.runner.run()

    assert len(sim.model.submitted) == 1, "a download failure must not cause a regeneration"
    assert sim.repo.get_job(JOB).status.value == "complete"
    assert len([g for g in sim.ledger.generations if g.credits_mc]) == 1


# --------------------------------------------------------------------------- #
# Provider-side failures do not consume the user's budget
# --------------------------------------------------------------------------- #


def test_a_failed_provider_task_is_resubmitted_and_costs_the_user_nothing(tmp_path):
    """`docs/06 §5.2`: the vendor does not charge for a failed generation, so there is nothing
    to pass through — and the retry budget the user paid for is untouched."""
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=1, segments=1), behaviour=Behaviour.FAIL
    )
    sim.start()
    run_until(
        sim, lambda: sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01")).resubmissions >= 1
    )

    poll = sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01"))
    assert poll.resubmissions >= 1
    unbilled = [g for g in sim.ledger.generations if not g.credits_mc]
    assert unbilled and all(g.failure_kind is FailureKind.API_ERROR for g in unbilled)

    sim.model.behaviour = Behaviour.SUCCEED
    sim.runner.run()
    assert sim.repo.get_job(JOB).status.value == "complete"
    assert gen("clip-01#2") not in {s.id for s in sim.repo.steps(JOB)}


def test_resubmissions_are_capped_so_a_dead_provider_escalates(tmp_path):
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=1, segments=1), behaviour=Behaviour.FAIL
    )
    sim.start()
    sim.runner.run()

    poll = sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01"))
    assert poll.status is StepStatus.ESCALATED
    assert poll.resubmissions == MAX_RESUBMISSIONS
    assert sim.user_charged_mc() == 0


def test_an_invalid_payload_escalates_immediately_instead_of_retrying(tmp_path):
    """Our compiler bug. The API rejects it before generating, so cost is $0 — and an identical
    retry fails identically."""
    plan = build_film_plan(clips=1, segments=1, duration_s=99)  # outside H3's 4-15s range
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(gen("clip-01"))
    assert step.status is StepStatus.ESCALATED
    assert step.error is not None
    assert step.error["failure_kind"] == FailureKind.INVALID_PAYLOAD.value
    assert sim.user_charged_mc() == 0
    assert len(sim.ledger.generations) == 1, "a zero-credit row is still written (AC-M1-09)"


# --------------------------------------------------------------------------- #
# Stalls, end to end
# --------------------------------------------------------------------------- #


class QueuedStallModel(FakeVideoModel):
    """A task frozen in `queued`.

    The shipped `Behaviour.STALL` reports `running`, which is the reference failure and the one
    that cannot be cancelled. This variant exists to exercise the *other* branch of the
    escalation order — the cheap one, where cancel is available (`docs/06 §5.2` case 1).
    """

    def poll(self, ref):
        self._tasks[ref.external_task_id].polls += 1
        return TaskState(status=TaskStatus.QUEUED, updated_at_external="frozen")


def test_a_stalled_queued_task_is_cancelled_then_resubmitted_with_no_duplicate_cost(tmp_path):
    sim = build_simulation(
        tmp_path,
        plan=build_film_plan(clips=1, segments=1),
        stall=StallPolicy(threshold_s=60.0, running_race_threshold_s=120.0),
    )
    sim.rt.model = QueuedStallModel()
    sim.start()
    sim.runner.run()

    poll = sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01"))
    assert any("cancel: cancelled" in note for note in poll.notes)
    assert poll.resubmissions == MAX_RESUBMISSIONS
    assert poll.status is StepStatus.ESCALATED
    stalled = [g for g in sim.ledger.generations if g.failure_kind is FailureKind.STALLED]
    assert stalled and not any(g.absorbed for g in stalled), (
        "a cancelled queued task is clean: no duplicate to absorb"
    )
    assert sim.user_charged_mc() == 0


def test_a_stalled_running_task_is_raced_and_the_duplicate_is_absorbed_by_us(tmp_path):
    """AC-M1-10 and `CLAUDE.md` rule 7: a `running` task cannot be cancelled, so we resubmit
    and eat the duplicate rather than billing the user twice for one clip."""
    sim = build_simulation(
        tmp_path,
        plan=build_film_plan(clips=1, segments=1),
        behaviour=Behaviour.STALL,
        stall=StallPolicy(threshold_s=60.0, running_race_threshold_s=120.0),
    )
    sim.start()
    sim.runner.run()

    poll = sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01"))
    assert any("cancel refused as expected: not_cancellable" in note for note in poll.notes)
    absorbed = [g for g in sim.ledger.generations if g.absorbed]
    assert len(absorbed) == MAX_RESUBMISSIONS
    assert all(g.vendor_charged and g.credits_mc == 0 for g in absorbed), (
        "the vendor charged us; the user must not be charged"
    )
    assert sim.user_charged_mc() == 0
    assert len(sim.model.submitted) == 1 + MAX_RESUBMISSIONS


def test_the_stall_clock_only_advances_while_the_provider_is_frozen(tmp_path):
    """A healthy task polls indefinitely without ever tripping the stall detector."""
    sim = build_simulation(
        tmp_path,
        plan=build_film_plan(clips=1, segments=1),
        polls_until_done=30,
        stall=StallPolicy(threshold_s=60.0, running_race_threshold_s=120.0),
    )
    sim.start()
    sim.runner.run()

    assert len(sim.model.submitted) == 1
    assert sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01")).resubmissions == 0
    assert sim.repo.get_job(JOB).status.value == "complete"
