"""Direct tests for the public surface the end-to-end suites only reach indirectly.

The behavioural suites drive whole films, which is the right way to test a scheduler but leaves each
handler and port covered only by implication. This module calls them by name, so a change that
breaks one produces a failure that points at it rather than at "the 23-clip film stalled".
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain.capabilities import MINIMAX_H3
from pfs_contracts.domain.enums import ClipRole, FailureKind, GenMode, QCVerdict, TaskStatus
from pfs_contracts.domain.errors import (
    NON_RETRYABLE,
    REFETCH_NOT_REGENERATE,
    BalanceExhausted,
    DownloadStalled,
    InvalidPayload,
    ProviderApiError,
    TaskStalled,
)
from pfs_contracts.fakes import Behaviour, FakeDownloadHang
from pfs_orchestrator.clock import ManualClock
from pfs_orchestrator.graph import JobStepSpec, build_job_graph, step_id
from pfs_orchestrator.handlers import (
    Disposition,
    StepOutcome,
    _build_clip_spec,
    _content_id,
    _resolve_frames,
    failure_kind_of,
    handle_chain_frame,
    handle_fetch,
    handle_gate,
    handle_poll,
    handle_qc,
    handle_release,
    handle_reserve,
    handle_stage_work,
    handler_for,
    record_unbilled_generation,
    run_deferred_validation,
)
from pfs_orchestrator.ports import (
    FakeFrameInspector,
    FakeQCJudge,
    FakeStageWork,
    InMemorySpecStore,
    Workspace,
    qc_reject,
)
from pfs_orchestrator.queues import Topic, publish_ready
from pfs_orchestrator.repository import InMemoryStepRepository, OutputCache
from pfs_orchestrator.simulation import (
    MISSING_PROP,
    build_film_plan,
    build_simulation,
    build_transition_spec,
)
from pfs_orchestrator.state import Job, JobStatus, JobStep, Stage, StepStatus

JOB = "job-1"


def run_until(sim, predicate, *, max_iter: int = 2000) -> None:
    for _ in range(max_iter):
        if predicate():
            return
        if not sim.runner.wave() and not sim.runner._advance_to_next_deadline():
            break
    assert predicate(), "the condition under test never held"


# --------------------------------------------------------------------------- #
# clock
# --------------------------------------------------------------------------- #


def test_a_bound_queue_moves_with_the_clock():
    """One clock, or a deferred poll deadlocks against a message the queue is still holding."""
    from pfs_contracts.fakes import FakeQueue

    clock = ManualClock()
    queue = FakeQueue()
    clock.bind(queue)
    queue.enqueue("t", {}, delay_s=10.0)

    assert queue.dequeue("t") is None
    clock.advance(10.0)
    assert queue.dequeue("t") is not None
    assert clock.now() == queue.now == 10.0


def test_time_does_not_run_backwards():
    with pytest.raises(ValueError, match="backwards"):
        ManualClock().advance(-1.0)


def test_binding_something_without_advance_is_harmless():
    clock = ManualClock()
    clock.bind(object())
    assert clock.advance(1.0) == 1.0


# --------------------------------------------------------------------------- #
# the provider error taxonomy, now a contract (docs/ccr/orchestrator-provider-error-taxonomy)
# --------------------------------------------------------------------------- #


def test_a_provider_error_is_read_off_its_kind_not_its_class():
    """The point of `pfs_contracts.domain.errors`: consumers branch on DATA, so a provider
    growing a new failure mode does not make every `except` clause here wrong."""
    for exc, kind in [
        (BalanceExhausted("insufficient_balance_error (1008)"), FailureKind.BALANCE),
        (ProviderApiError("502 bad gateway"), FailureKind.API_ERROR),
        (InvalidPayload("duration 99s outside range"), FailureKind.INVALID_PAYLOAD),
        (TaskStalled("47 minutes, no update"), FailureKind.STALLED),
        (DownloadStalled("stalled at 262144 bytes"), FailureKind.DOWNLOAD),
    ]:
        assert failure_kind_of(exc) is kind


def test_a_download_stall_is_still_a_timeout_error():
    """Load-bearing and permanent. `DownloadStalled` replaced `fakes.FakeDownloadHang`, which was
    a `TimeoutError`; a download that stops being recognised as one escapes its handler and stops
    becoming a re-fetch — which is one step from a regeneration the user pays for."""
    assert isinstance(DownloadStalled("x"), TimeoutError)
    assert FakeDownloadHang is DownloadStalled


def test_the_vendor_charged_for_exactly_one_failure_kind():
    """`docs/06 §5.2`: the video already exists server-side, so the single charge stands and the
    correct response is to resume the download."""
    assert DownloadStalled("x").vendor_charged
    for exc in (
        BalanceExhausted("x"),
        ProviderApiError("x"),
        InvalidPayload("x"),
        TaskStalled("x"),
    ):
        assert not exc.vendor_charged


def test_the_two_kinds_that_must_never_be_resubmitted():
    """A 402 pauses the whole job instead; an invalid payload is our bug and fails identically."""
    assert sorted(NON_RETRYABLE) == sorted([FailureKind.INVALID_PAYLOAD, FailureKind.BALANCE])
    assert FailureKind.API_ERROR not in NON_RETRYABLE
    assert FailureKind.STALLED not in NON_RETRYABLE


def test_only_a_download_is_refetched_rather_than_regenerated():
    assert sorted(REFETCH_NOT_REGENERATE) == [FailureKind.DOWNLOAD]
    assert FailureKind.STALLED not in REFETCH_NOT_REGENERATE, (
        "a stalled task has produced nothing to re-fetch; it needs a resubmission"
    )


def test_a_malformed_request_we_built_is_not_treated_as_transient():
    """`Capabilities.validate_request` and `ClipSpec`'s validators raise plain `ValueError`, so
    the fallback has to place them on the non-retryable side rather than retry a request that
    will be rejected identically forever."""
    assert failure_kind_of(ValueError("duration 99s outside supported range")) is (
        FailureKind.INVALID_PAYLOAD
    )
    assert failure_kind_of(ValueError("x")) in NON_RETRYABLE


def test_an_unrecognised_exception_gets_the_steps_normal_retry_budget():
    """A handler bug must become a step outcome, not kill the worker and take every other
    in-flight lease with it."""
    assert failure_kind_of(RuntimeError("something odd")) is FailureKind.API_ERROR
    assert FailureKind.API_ERROR not in NON_RETRYABLE


# --------------------------------------------------------------------------- #
# ports and their fakes
# --------------------------------------------------------------------------- #


def test_the_spec_store_keeps_every_version_with_its_author():
    store = InMemorySpecStore()
    clip = build_film_plan(clips=1, segments=1).clips[0]
    original = build_transition_spec(clip, props=(MISSING_PROP,))
    assert store.put(clip.clip_id, original, created_by="planner") == 1
    assert store.version(clip.clip_id) == 1

    repaired = build_transition_spec(clip)
    assert store.put(clip.clip_id, repaired, created_by="repair:V10") == 2
    assert store.current(clip.clip_id) == repaired
    assert [author for _, author in store.history(clip.clip_id)] == ["planner", "repair:V10"]


def test_an_unknown_clip_has_no_versions():
    assert InMemorySpecStore().version("nope") == 0


def test_the_frame_inspector_reports_per_frame_objects(tmp_path):
    inspector = FakeFrameInspector(objects={"a.png": ("tank",)}, default_objects=("floor",))
    assert inspector.inspect(tmp_path / "a.png").objects_visible == ("tank",)
    assert inspector.inspect(tmp_path / "b.png").objects_visible == ("floor",)
    assert [p.name for p in inspector.inspected] == ["a.png", "b.png"]


def test_a_segment_heads_anchor_still_counts_as_a_resolved_frame(tmp_path):
    """V11 rejects `source_photo` to catch an opening described from the ORIGINAL when a chain
    frame is what will be fed. A head's anchor IS the resolved first frame."""
    assert FakeFrameInspector().inspect(tmp_path / "a.png").source == "resolved_frame"


def test_the_qc_judge_follows_its_script_then_passes(tmp_path):
    judge = FakeQCJudge(script={"c1": [qc_reject("c1", rules=("V5",))]})
    assert judge.judge("c1", 1, tmp_path / "v.mp4").verdict is QCVerdict.REPAIR
    assert judge.judge("c1", 2, tmp_path / "v.mp4").verdict is QCVerdict.PASS
    assert judge.judge("c2", 1, tmp_path / "v.mp4").verdict is QCVerdict.PASS
    assert judge.judged == [("c1", 1), ("c1", 2), ("c2", 1)]


def test_stage_work_records_calls_and_can_be_made_to_fail():
    work = FakeStageWork(fail_on={("ingest", "a1")})
    with pytest.raises(RuntimeError, match="injected failure"):
        work("ingest", "a1")
    assert work("ingest", "a1") == "ingest/a1"  # fail_times=1, so the retry succeeds
    assert work.calls == [("ingest", "a1"), ("ingest", "a1")]


def test_the_workspace_keeps_each_attempts_output_separate(tmp_path):
    """`gen/{clip_id}/{attempt}.mp4`: overwriting attempt 1 would destroy the rejected take the
    repair ladder's evidence and the prompt ledger both need."""
    ws = Workspace(root=tmp_path)
    assert ws.generation("clip-01", 1) != ws.generation("clip-01", 2)
    assert ws.chain_frame("clip-01").name == "clip-01_last.png"
    assert ws.anchor("asset-01").name == "asset-01_16x9.png"


def test_ensure_anchor_is_idempotent(tmp_path):
    ws = Workspace(root=tmp_path)
    first = ws.ensure_anchor("asset-01")
    body = first.read_bytes()
    assert ws.ensure_anchor("asset-01").read_bytes() == body


# --------------------------------------------------------------------------- #
# repository
# --------------------------------------------------------------------------- #


def test_reads_and_writes_are_copies_not_shared_references():
    """What makes the kill-the-worker tests honest: a worker that mutates a step it read and then
    dies must not have persisted anything."""
    repo = InMemoryStepRepository()
    repo.upsert_graph(build_job_graph(build_film_plan(clips=1, segments=1)))
    ident = step_id(JOB, Stage.INGEST, "asset-01")

    held = repo.get_step(ident)
    held.output_ref = "never-saved"
    assert repo.get_step(ident).output_ref is None


def test_jobs_are_stored_and_returned_as_copies():
    repo = InMemoryStepRepository()
    repo.save_job(Job(id=JOB, tenant_id="t"))
    fetched = repo.get_job(JOB)
    fetched.status = JobStatus.FAILED
    assert repo.get_job(JOB).status is JobStatus.CREATED


def test_insert_steps_adds_only_what_is_new():
    repo = InMemoryStepRepository()
    step = JobStep(id="s1", job_id=JOB, stage=Stage.GENERATE, item_key="clip-01#2")
    assert repo.insert_steps([step]) == 1
    assert repo.insert_steps([step]) == 0
    assert [s.id for s in repo.steps(JOB)] == ["s1"]


def test_rewire_repoints_a_pending_step():
    repo = InMemoryStepRepository()
    repo.insert_steps(
        [JobStep(id="s1", job_id=JOB, stage=Stage.CHAIN_FRAME, item_key="c1", depends_on=("old",))]
    )
    repo.rewire("s1", ("new",))
    assert repo.get_step("s1").depends_on == ("new",)


def test_rewiring_a_step_that_has_already_started_is_refused():
    """Changing what a running step waited for, after the fact, is a lie about causality."""
    repo = InMemoryStepRepository()
    repo.insert_steps(
        [
            JobStep(
                id="s1",
                job_id=JOB,
                stage=Stage.CHAIN_FRAME,
                item_key="c1",
                status=StepStatus.RUNNING,
            )
        ]
    )
    with pytest.raises(RuntimeError, match="already"):
        repo.rewire("s1", ("new",))


def test_status_reads_do_not_hand_out_rows(tmp_path):
    """The scheduler asks for statuses on every tick and after every applied outcome. Answering
    a question about one enum by deep-copying every row made the 23-clip film ~7x slower than it
    needed to be, so these reads return statuses and copy nothing."""
    repo = InMemoryStepRepository()
    repo.upsert_graph(build_job_graph(build_film_plan(clips=2, segments=1)))
    ident = step_id(JOB, Stage.INGEST, "asset-01")

    statuses = repo.statuses(JOB)
    assert statuses[ident] is StepStatus.PENDING
    assert all(isinstance(v, StepStatus) for v in statuses.values())

    by_stage = repo.stage_statuses(JOB)
    assert by_stage[Stage.INGEST] == {StepStatus.PENDING}
    assert set(by_stage) <= set(Stage)


def test_filtered_reads_copy_only_what_they_return(tmp_path):
    repo = InMemoryStepRepository()
    repo.upsert_graph(build_job_graph(build_film_plan(clips=2, segments=1)))
    ident = step_id(JOB, Stage.INGEST, "asset-01")

    step = repo.get_step(ident)
    step.transition_to(StepStatus.READY, now=1.0)
    repo.save_step(step)

    ready = repo.steps_with_status(JOB, StepStatus.READY)
    assert [s.id for s in ready] == [ident]

    # Still copies: a caller mutating what it got back must not write through to the store.
    ready[0].output_ref = "never-saved"
    assert repo.get_step(ident).output_ref is None
    assert repo.steps_with_status(JOB, StepStatus.SUCCEEDED) == []


def test_the_cache_counts_hits_and_misses():
    cache = OutputCache()
    assert cache.get("k") is None
    cache.put("k", "ref")
    assert cache.get("k") == "ref"
    assert (cache.hits, cache.misses, len(cache)) == (1, 1, 1)


# --------------------------------------------------------------------------- #
# queues
# --------------------------------------------------------------------------- #


def test_publishing_a_hint_lands_on_the_stages_own_topic():
    from pfs_contracts.fakes import FakeQueue

    queue = FakeQueue()
    publish_ready(queue, job_id=JOB, step_id="s1", stage=Stage.GENERATE)
    assert queue.depth(Topic.GENERATION.value) == 1
    assert queue.dequeue(Topic.GENERATION.value)[1]["step_id"] == "s1"


def test_a_delayed_hint_is_held_back_to_match_not_before():
    from pfs_contracts.fakes import FakeQueue

    queue = FakeQueue()
    publish_ready(queue, job_id=JOB, step_id="s1", stage=Stage.POLL, delay_s=10.0)
    assert queue.dequeue(Topic.GENERATION.value) is None
    queue.advance(10.0)
    assert queue.dequeue(Topic.GENERATION.value) is not None


# --------------------------------------------------------------------------- #
# handlers, called directly
# --------------------------------------------------------------------------- #


def test_every_stage_resolves_to_a_handler():
    for stage in Stage:
        assert callable(handler_for(stage))


def test_a_stage_without_a_bespoke_handler_delegates_to_the_port():
    """ASSEMBLE moved out of this set when the real assembly step was written.

    It joins CHAIN_FRAME for the same reason: both need the accepted-take lookup and the plan's
    order, which is orchestration, and both delegate the actual media work to a port. The boundary
    this test guards is that no MEDIA work happens in this package — `handle_assemble` calls
    `film_assembler.assemble_cuts` and touches no frames itself.
    """
    assert handler_for(Stage.INGEST) is handle_stage_work
    assert handler_for(Stage.COMPILE) is handle_stage_work
    assert handler_for(Stage.GENERATE) is not handle_stage_work
    assert handler_for(Stage.ASSEMBLE) is not handle_stage_work


def test_handle_stage_work_returns_the_ports_output_ref(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.INGEST, "asset-01"))
    outcome = handle_stage_work(sim.rt, step)
    assert outcome.disposition is Disposition.SUCCEEDED
    assert outcome.output_ref == "ingest/asset-01"


def test_handle_gate_records_the_approval(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.GATE_A, "film"))
    assert handle_gate(sim.rt, step).output_ref == "gate_a:approved"


def test_handle_reserve_prices_the_segment_ceiling(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.RESERVE, "seg-1"))
    outcome = handle_reserve(sim.rt, step)

    reservation = sim.ledger.reservation(outcome.output_ref or "")
    assert reservation.reserved_mc == 2 * 5000 * sim.plan.retry_budget
    assert reservation.estimate_basis["retry_budget"] == sim.plan.retry_budget
    assert reservation.expires_at == sim.rt.reservation_ttl_s


def test_handle_release_returns_the_unspent_remainder(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.RESERVE, "seg-1")).status
        is StepStatus.SUCCEEDED,
    )
    outcome = handle_release(sim.rt, sim.repo.get_step(step_id(JOB, Stage.RELEASE, "seg-1")))
    assert "released" in outcome.note
    assert sim.ledger.open_reservations(JOB) == []


def test_handle_release_tolerates_a_segment_with_no_reservation(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    outcome = handle_release(sim.rt, sim.repo.get_step(step_id(JOB, Stage.RELEASE, "seg-1")))
    assert outcome.disposition is Disposition.SUCCEEDED
    assert outcome.note == "no reservation to release"


def test_run_deferred_validation_reports_a_clean_spec(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    frame = sim.workspace.ensure_anchor("asset-01")

    gate = run_deferred_validation(sim.rt, step, frame)
    assert gate.outcome is None
    assert gate.repairs == []
    assert gate.notes == []


def test_handle_poll_short_circuits_when_nothing_was_submitted(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    poll = sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01"))
    outcome = handle_poll(sim.rt, poll)
    assert outcome.note == "no external task (cache hit upstream)"


def test_handle_fetch_short_circuits_when_nothing_was_submitted(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    fetch = sim.repo.get_step(step_id(JOB, Stage.FETCH, "clip-01"))
    assert handle_fetch(sim.rt, fetch).note == "nothing to fetch (cache hit upstream)"


def test_handle_qc_returns_the_video_path_on_a_pass(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.FETCH, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    qc = sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01"))
    outcome = handle_qc(sim.rt, qc)
    assert outcome.disposition is Disposition.SUCCEEDED
    assert outcome.output_ref == sim.repo.get_step(step_id(JOB, Stage.FETCH, "clip-01")).output_ref


def test_handle_qc_refuses_to_judge_without_a_video(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    with pytest.raises(RuntimeError, match="no video to judge"):
        handle_qc(sim.rt, sim.repo.get_step(step_id(JOB, Stage.QC, "clip-01")))


def test_handle_chain_frame_refuses_without_an_accepted_clip(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    with pytest.raises(RuntimeError, match="no accepted clip"):
        handle_chain_frame(sim.rt, sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")))


def test_record_unbilled_generation_writes_a_zero_credit_row(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    record_unbilled_generation(
        sim.rt, step, sim.plan.clip("clip-01"), kind=FailureKind.API_ERROR, note="502"
    )
    row = sim.ledger.generations[-1]
    assert (row.credits_mc, row.vendor_charged, row.absorbed) == (0, False, False)
    assert row.failure_kind is FailureKind.API_ERROR


def test_a_non_absorbed_download_failure_is_refused_as_an_unbilled_row(tmp_path):
    """DOWNLOAD is the one non-absorbed kind the vendor DID charge for (`docs/06 §5.2`). Writing
    it off here would under-report COGS and quietly hand the user a free clip that cost us money —
    the video exists server-side, so it re-fetches and the single charge stands."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    with pytest.raises(ValueError, match="the vendor DID charge for"):
        record_unbilled_generation(
            sim.rt, step, sim.plan.clip("clip-01"), kind=FailureKind.DOWNLOAD
        )


def test_a_fetch_failure_retries_the_download_not_the_generation(tmp_path):
    """`REFETCH_NOT_REGENERATE` is checked, not assumed: a kind outside it is a fetch failure
    whose artifact may genuinely not exist, so the note must stop claiming otherwise."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    run_until(
        sim,
        lambda: sim.repo.get_step(step_id(JOB, Stage.POLL, "clip-01")).status
        is StepStatus.SUCCEEDED,
    )
    fetch = sim.repo.get_step(step_id(JOB, Stage.FETCH, "clip-01"))

    sim.model.behaviour = Behaviour.DOWNLOAD_HANG
    hung = handle_fetch(sim.rt, fetch)
    assert hung.disposition is Disposition.RETRY
    assert hung.error is not None and hung.error["failure_kind"] == FailureKind.DOWNLOAD.value
    assert "already exists server-side" in hung.note

    def explode(ref, dest):
        raise ProviderApiError("connection reset")

    sim.rt.model.fetch = explode  # type: ignore[method-assign]
    other = handle_fetch(sim.rt, fetch)
    assert other.disposition is Disposition.RETRY
    assert "already exists server-side" not in other.note
    assert "retrying the download, not the generation" in other.note


def test_record_unbilled_generation_marks_an_absorbed_duplicate_as_vendor_charged(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    record_unbilled_generation(
        sim.rt,
        step,
        sim.plan.clip("clip-01"),
        kind=FailureKind.STALLED,
        absorbed=True,
    )
    row = sim.ledger.generations[-1]
    assert row.vendor_charged and row.absorbed and row.credits_mc == 0


# --------------------------------------------------------------------------- #
# scheduler internals worth naming
# --------------------------------------------------------------------------- #


def test_apply_walks_the_state_machine_rather_than_assigning_a_status(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.worker.lease(step_id(JOB, Stage.INGEST, "asset-01"))
    assert step is not None

    applied = sim.scheduler.apply(step, StepOutcome(Disposition.SUCCEEDED, output_ref="done"))
    assert applied.status is StepStatus.SUCCEEDED
    assert applied.output_ref == "done"
    assert applied.lease_owner is None


def test_apply_defers_without_consuming_an_attempt(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    step = sim.worker.lease(step_id(JOB, Stage.INGEST, "asset-01"))
    assert step is not None

    applied = sim.scheduler.apply(step, StepOutcome(Disposition.DEFER, delay_s=10.0))
    assert applied.status is StepStatus.READY
    assert applied.not_before == sim.clock.now() + 10.0
    assert applied.attempt == 1  # set by the lease, not incremented by the defer


def test_extend_for_retry_creates_the_next_attempts_whole_cycle(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    created = sim.scheduler.extend_for_retry("clip-01", 1, ("V5",))

    assert [c.rsplit(":", 2)[1] for c in created] == ["generate", "poll", "fetch", "qc"]
    generate = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01#2"))
    assert generate.repairs == ("V5",)
    assert step_id(JOB, Stage.RESERVE, "seg-1") in generate.depends_on
    # And the chain frame now waits on the NEW attempt.
    chain = sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01"))
    assert chain.depends_on == (step_id(JOB, Stage.QC, "clip-01#2"),)


def test_a_retry_of_a_chained_clip_still_depends_on_its_predecessor(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    sim.scheduler.extend_for_retry("clip-02", 1, ())
    generate = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-02#2"))
    assert step_id(JOB, Stage.CHAIN_FRAME, "clip-01") in generate.depends_on


def test_worker_run_step_turns_a_raising_handler_into_a_retry(tmp_path):
    """An exception escaping to the process would take every other in-flight step's lease with
    it."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    sim.stage_work.fail_on.add(("ingest", "asset-01"))
    sim.stage_work.fail_times = 99

    step = sim.worker.lease(step_id(JOB, Stage.INGEST, "asset-01"))
    assert step is not None
    applied = sim.worker.run_step(step)

    assert applied.status is StepStatus.READY  # retrying, with a backoff
    assert applied.error is not None
    assert applied.error["failure_kind"] == FailureKind.API_ERROR.value


def test_a_run_report_lists_everything_that_executed(sim):
    report = sim.runner.run()
    assert len(report.executed) == sum(len(w) for w in report.waves)
    assert report.wave_of(f"{JOB}:{Stage.DELIVER.value}:film") == len(report.waves) - 1
    assert report.wave_of("nope") is None


# --------------------------------------------------------------------------- #
# graph blueprint
# --------------------------------------------------------------------------- #


def test_a_step_blueprint_starts_pending_and_knows_whether_it_is_a_gate():
    gate = JobStepSpec(id="g", stage=Stage.GATE_A, item_key="film")
    work = JobStepSpec(id="w", stage=Stage.INGEST, item_key="a1")
    assert gate.starts_awaiting_input and not work.starts_awaiting_input
    assert gate.initial_status is StepStatus.PENDING


def test_capabilities_are_read_rather_than_assumed(tmp_path):
    """A provider without `last_frame` cannot chain at all, so the submitted request must not
    carry one (`Capabilities.supports_chaining`)."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.rt.model.caps = MINIMAX_H3.model_copy(update={"last_frame": False})
    sim.start()
    sim.runner.run()

    assert sim.model.submitted
    assert all(spec.last_frame is None for spec in sim.model.submitted)
    assert not sim.rt.model.caps.supports_chaining


def test_a_task_state_is_terminal_only_when_the_provider_says_so():
    from pfs_contracts.domain.values import TaskState

    assert TaskState(status=TaskStatus.SUCCEEDED, updated_at_external="t").is_terminal
    assert not TaskState(status=TaskStatus.RUNNING, updated_at_external="t").is_terminal


# --------------------------------------------------------------------------- #
# A scripted clip: reference mode, no anchors on either side
# --------------------------------------------------------------------------- #


def _make_scripted(sim, clip_id: str = "clip-01"):
    """Replace the planner's spec with a scripted one, the way a scripted film's would arrive."""
    spec = sim.rt.specs.current(clip_id)
    scripted = spec.model_copy(
        update={
            "from_photo": clip_id,
            "to_photo": clip_id,
            "occluder": None,
            "role": ClipRole.HARD_CUT,
            "scene_text": "A study team member sits at a workstation as documents pile up.",
            "reference_asset_ids": ("asset-01",),
        }
    )
    sim.rt.specs.put(clip_id, scripted, created_by="test:scripted")
    return scripted


def test_a_scripted_clip_resolves_no_anchors_at_all(tmp_path):
    """Not a missing frame — there is no frame to resolve. Reference roles and
    first_frame/last_frame are mutually exclusive on H3, so a scripted clip can carry neither.
    """
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    _make_scripted(sim)

    first, last = _resolve_frames(sim.rt, sim.rt.plan.clip("clip-01"))
    assert first is None and last is None


def test_a_scripted_clip_is_submitted_in_reference_mode_with_its_look_references(tmp_path):
    """The mode is read off the spec rather than assumed. `ClipSpec._modes_are_exclusive` would
    refuse the mix, so getting this wrong is a hard failure rather than a quiet one."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    scripted = _make_scripted(sim)
    clip = sim.rt.plan.clip("clip-01")

    clip_spec = _build_clip_spec(
        sim.rt, clip, scripted, None, None, attempt=1,
        step=sim.rt.repo.get_step(step_id(sim.rt.plan.job_id, Stage.GENERATE, "clip-01")),
    )
    assert clip_spec.mode is GenMode.REFERENCE
    assert clip_spec.first_frame is None and clip_spec.last_frame is None
    assert [p.name for p in clip_spec.reference_images] == [
        sim.workspace.ensure_anchor("asset-01").name
    ]


def test_a_keyframe_clip_is_unchanged_by_the_scripted_branch(tmp_path):
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    clip = sim.rt.plan.clip("clip-01")
    first, last = _resolve_frames(sim.rt, clip)
    assert first is not None

    clip_spec = _build_clip_spec(
        sim.rt, clip, sim.rt.specs.current("clip-01"), first, last, 1,
        sim.rt.repo.get_step(step_id(sim.rt.plan.job_id, Stage.GENERATE, "clip-01")),
    )
    assert clip_spec.mode is GenMode.KEYFRAME
    assert clip_spec.reference_images == []


def test_too_many_reference_images_is_refused_before_the_paid_call(tmp_path):
    """Checked here as well as at planning time, because a repair or a re-plan can change the
    spec after the plan was made."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    scripted = _make_scripted(sim).model_copy(
        update={"reference_asset_ids": tuple(f"asset-{n:02d}" for n in range(1, 12))}
    )
    with pytest.raises(ValueError, match="accepts at most 9"):
        _build_clip_spec(
            sim.rt, sim.rt.plan.clip("clip-01"), scripted, None, None, 1,
            sim.rt.repo.get_step(step_id(sim.rt.plan.job_id, Stage.GENERATE, "clip-01")),
        )


def test_the_deferred_gate_is_skipped_for_a_scripted_clip_and_says_so(tmp_path):
    """V10/V11 need the RESOLVED first frame and a scripted clip has none. Skipped and stated,
    never silently passed: V11 exists to catch an opening described from the wrong image, and
    "there was no image" is a different fact from "the image agreed"."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    _make_scripted(sim)
    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))

    gate = run_deferred_validation(sim.rt, step, None)
    assert gate.outcome is None
    assert any("V10/V11 not run" in n for n in gate.notes)


def test_a_scripted_clip_cannot_share_a_cache_key_with_a_keyframe_one(tmp_path):
    """`_content_id` returns a fixed marker for an absent anchor rather than dropping it, so the
    key keeps its arity. Two clips whose specs hash the same must still key differently when one
    has anchors and the other does not."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=1, segments=1))
    sim.start()
    real = sim.workspace.ensure_anchor("asset-01")
    assert _content_id(None) == "no-anchor"
    assert _content_id(real) != _content_id(None)
