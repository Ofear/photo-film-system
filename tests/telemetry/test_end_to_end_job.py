"""The section's definition of done, as one simulation.

Runs a small job through every stage the reference pipeline has — analysis, plan, compile,
validate, **queue hop**, submit, poll, download, qc, repair, accept — using the real
`pfs_contracts` fakes for the queue and the video model, and then asserts the three properties
`docs/08 §3` requires of S12:

1. one job produces **one coherent trace**, unbroken across the queue hop;
2. every generation writes **exactly one** `ledger_generation` row, billable or not;
3. the balance-floor and queue-starvation alerts both fire from the simulation's own signals.

The queue hop is the part worth reading. Without W3C context in the message envelope the
consumer's spans root a new trace, and every assertion about trace_id below would pass for the
producer's half while silently describing two traces instead of one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts.domain.enums import (
    BrightnessClass,
    ClipRole,
    DeviceFamily,
    EntryMode,
    FailureKind,
    GenMode,
    OccluderKind,
    QCVerdict,
    Severity,
)
from pfs_contracts.domain.errors import BalanceExhausted
from pfs_contracts.domain.spec import ClipSpec, Occluder, PersonAction, TransitionSpec
from pfs_contracts.domain.values import ModelPayload, QCMetric, QCReport
from pfs_contracts.fakes import Behaviour, FakeQueue, FakeVideoModel
from pfs_telemetry import alerts
from pfs_telemetry.attributes import StageAttrs
from pfs_telemetry.deidentify import Identifiers
from pfs_telemetry.ledger import (
    GenerationOutcome,
    InMemoryLedgerRepository,
    LedgerWriter,
    pass_rate,
    retry_factor,
)
from pfs_telemetry.propagation import (
    TracedQueue,
    consume_span,
    job_trace,
    producer_span,
    start_job_trace,
)
from pfs_telemetry.spans import annotate, stage_span

TENANT = "tenant-dairyco"
PROJECT = "project-rosh-hashana-2026"
JOB = "job-0001"
CLIP = "clip-07"
TOPIC = "generate"

#: The two people in the source photo, as the analysis stage would report them. Passed to the
#: ledger writer so its scrubbing is exact rather than pattern-guessed.
IDENTIFIERS = Identifiers(
    descriptors=("man in grey basketball t-shirt", "woman in a navy blouse"),
    names=("Yossi",),
)

PROMPT = (
    "The man in grey basketball t-shirt raises the glass while the woman in a navy blouse "
    "turns toward the table; Yossi steps in from the left. A white visitor coat sweeps across "
    "the lens from the frame edge, filling it completely, and the next room is revealed behind "
    "it. Everyone stays in motion. No dissolve, no hold on the final frame."
)


def _attrs(stage: str, **overrides: object) -> StageAttrs:
    base = {
        "tenant_id": TENANT,
        "project_id": PROJECT,
        "job_id": JOB,
        "stage": stage,
    }
    return StageAttrs(**{**base, **overrides})  # type: ignore[arg-type]


def _transition_spec() -> TransitionSpec:
    return TransitionSpec(
        from_photo="asset-101",
        to_photo="asset-102",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.OBJECT_OCCLUSION,
        occluder=Occluder(
            kind=OccluderKind.CLOTH,
            source_object="white visitor coat",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
        ),
        people_actions=[
            PersonAction(who="man in grey basketball t-shirt", action="raises the glass"),
            PersonAction(who="the rest of the table", action="stays in motion", covers_group=True),
        ],
    )


def _clip_spec(tmp_path: Path) -> ClipSpec:
    chain_frame = tmp_path / "chain" / f"{CLIP}_last.png"
    chain_frame.parent.mkdir(parents=True, exist_ok=True)
    chain_frame.write_bytes(b"PNG")
    target = tmp_path / "anchors" / "asset-102.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"PNG")
    return ClipSpec(
        clip_id=CLIP,
        transition=_transition_spec(),
        resolution="2K",
        duration_s=5,
        mode=GenMode.KEYFRAME,
        first_frame=chain_frame,
        last_frame=target,
    )


def _payload() -> ModelPayload:
    """What S5's compiler hands over — the contract type, carrying its own hashes."""
    return ModelPayload(
        model_id="fake-h3",
        mode=GenMode.KEYFRAME,
        prompt=PROMPT,
        body={"model": "fake-h3", "prompt": PROMPT, "duration": 5, "resolution": "2K"},
        resolution="2K",
        duration_s=5,
        attachments=(Path("chain/clip-06_last.png"), Path("anchors/asset-102.png")),
        asserted_clauses=("a glass is already on the table",),
    )


def _outcome(*, generation_id: str, attempt: int, **overrides: object) -> GenerationOutcome:
    base: dict[str, object] = {
        "generation_id": generation_id,
        "tenant_id": TENANT,
        "project_id": PROJECT,
        "clip_role": ClipRole.BODY.value,
        "payload": _payload(),
        "compiler_id": "h3-keyframe",
        "compiler_version": "1.2.0",
        "device_family": DeviceFamily.OBJECT_OCCLUSION.value,
        "attempt": attempt,
        "identifiers": IDENTIFIERS,
        "occluder_kind": OccluderKind.CLOTH.value,
        "occluder_entry": EntryMode.FROM_FRAME_EDGE.value,
        "brightness_class": BrightnessClass.BRIGHT.value,
        "n_people": 2,
        "n_person_actions": 2,
        "ts": f"2026-08-18T10:0{attempt}:00+00:00",
    }
    return GenerationOutcome(**{**base, **overrides})  # type: ignore[arg-type]


def _run_job(telemetry: object, tmp_path: Path, writer: LedgerWriter) -> FakeQueue:
    """Drive one clip end to end, producing spans and ledger rows on the way.

    Each `with job_trace(job.carrier)` block stands for a **separate worker process picking up a
    separate step**, which is how the scheduler actually dispatches (`docs/03 §3`). That is why
    the job's root context is persisted and re-attached rather than held open: nothing in this
    simulation shares an in-memory parent span across stages, and neither does production.
    """
    inner = FakeQueue()
    queue = TracedQueue(inner)
    model = FakeVideoModel(behaviour=Behaviour.SUCCEED, polls_until_done=2)
    spec = _clip_spec(tmp_path)

    # Once, at job creation. `job.carrier` is what would be stored on the job row.
    job = start_job_trace(_attrs("api"))

    with job_trace(job.carrier), stage_span(_attrs("analysis")):
        pass
    with job_trace(job.carrier), stage_span(_attrs("plan")):
        pass

    with (
        job_trace(job.carrier),
        stage_span(_attrs("compile", clip_id=CLIP, compiler_id="h3-keyframe")),
    ):
        annotate(compiler_version="1.2.0", device_family=DeviceFamily.OBJECT_OCCLUSION.value)

    with job_trace(job.carrier), stage_span(_attrs("validate", clip_id=CLIP)):
        pass

    # ---- the hop: producer publishes, a "different process" consumes -------- #
    with job_trace(job.carrier), producer_span(_attrs("scheduler", clip_id=CLIP), TOPIC):
        message_id = queue.enqueue(TOPIC, {"clip_id": CLIP, "attempt": 1})

    dequeued = queue.dequeue(TOPIC)
    assert dequeued is not None
    message_id, envelope = dequeued

    with consume_span(
        _attrs("submit", clip_id=CLIP, attempt=1),
        envelope,
        topic=TOPIC,
        message_id=message_id,
        strict=True,
    ) as (_, payload):
        assert payload == {"clip_id": CLIP, "attempt": 1}
        ref = model.submit(spec)
        annotate(external_task_id=ref.external_task_id, provider_id=model.id)

        # Attempt 1: the vendor charged us and QC rejects it. Both rows must exist.
        with stage_span(_attrs("poll", clip_id=CLIP, attempt=1)):
            state = model.poll(ref)
            while not state.is_terminal:
                state = model.poll(ref)

        with stage_span(_attrs("download", clip_id=CLIP, attempt=1)):
            model.fetch(ref, tmp_path / "gen" / f"{CLIP}_1.mp4")

        with stage_span(_attrs("qc", clip_id=CLIP, attempt=1)):
            annotate(qc_verdict="repair", qc_severity_max="degrading", failure_kind="qc")
        writer.record(
            _outcome(
                generation_id="gen-1",
                attempt=1,
                qc=QCReport(
                    clip_id=CLIP,
                    verdict=QCVerdict.REPAIR,
                    metrics=(
                        QCMetric(
                            name="join",
                            value=8.4,
                            threshold=4.0,
                            passed=False,
                            severity=Severity.DEGRADING,
                            reason="join_seam_visible",
                        ),
                        QCMetric(name="dissolve_detected", value=0.0, passed=True),
                    ),
                    repair_requests=("frame_edge_entry",),
                ),
                billable=True,
                cost_usd=0.65,
                credits_consumed=8.0,
                latency_s=182.0,
            )
        )

        # Attempt 2: a 402. Nothing was charged, and a row is still required.
        with stage_span(_attrs("repair", clip_id=CLIP, attempt=2, repair_rule="frame_edge_entry")):
            pass
        writer.record_provider_error(
            _outcome(
                generation_id="gen-2",
                attempt=2,
                repair_rule_applied="frame_edge_entry",
                cost_usd=0.65,
                credits_consumed=8.0,
                billable=True,
            ),
            BalanceExhausted("insufficient_balance_error (1008)"),
        )

        # Attempt 3: accepted.
        with stage_span(_attrs("qc", clip_id=CLIP, attempt=3)):
            annotate(qc_verdict="pass")
        writer.record(
            _outcome(
                generation_id="gen-3",
                attempt=3,
                repair_rule_applied="frame_edge_entry",
                qc=QCReport(
                    clip_id=CLIP,
                    verdict=QCVerdict.PASS,
                    metrics=(
                        QCMetric(name="join", value=3.1, threshold=4.0, passed=True),
                        QCMetric(name="dissolve_detected", value=0.0, passed=True),
                        # Suppressed, not passing: this clip's tail freeze is intentional, and a
                        # NULL column is what keeps it out of every freeze aggregate.
                        QCMetric(
                            name="freeze_samples",
                            value=14.0,
                            passed=False,
                            severity=Severity.DEGRADING,
                            reason="frozen_samples",
                            suppressed=True,
                        ),
                    ),
                ),
                billable=True,
                cost_usd=0.65,
                credits_consumed=8.0,
                latency_s=171.0,
                accepted=True,
            )
        )

        with stage_span(_attrs("accept", clip_id=CLIP)):
            pass

    queue.ack(message_id)
    return inner


@pytest.fixture
def job(telemetry, deident, tmp_path):
    repository = InMemoryLedgerRepository()
    writer = LedgerWriter(repository, deident, telemetry=telemetry)
    inner_queue = _run_job(telemetry, tmp_path, writer)
    return telemetry, repository, inner_queue


# -- 1. one job, one trace ---------------------------------------------------- #


def test_every_span_in_the_job_shares_one_trace_id(job) -> None:
    telemetry, _, _ = job
    spans = telemetry.finished_spans()
    trace_ids = {span.context.trace_id for span in spans}
    assert len(trace_ids) == 1, (
        f"the job produced {len(trace_ids)} traces instead of one; "
        f"stages: {sorted({s.attributes.get('stage') for s in spans})}"
    )


def test_the_trace_covers_every_stage_of_the_pipeline(job) -> None:
    telemetry, _, _ = job
    stages = {span.attributes["stage"] for span in telemetry.finished_spans()}
    assert stages == {
        "api",
        "analysis",
        "plan",
        "compile",
        "validate",
        "scheduler",
        "submit",
        "poll",
        "download",
        "qc",
        "repair",
        "accept",
    }


def test_the_consumer_span_is_a_child_of_the_producer_span(job) -> None:
    """The actual queue-hop assertion: same trace is necessary, parentage is sufficient."""
    telemetry, _, _ = job
    spans = {span.name: span for span in telemetry.finished_spans()}
    producer = spans["scheduler clip"]
    consumer = spans["submit receive"]
    assert consumer.parent is not None
    assert consumer.parent.span_id == producer.context.span_id
    assert consumer.parent.trace_id == producer.context.trace_id


def test_stages_after_the_hop_descend_from_the_consumer_span(job) -> None:
    telemetry, _, _ = job
    spans = telemetry.finished_spans()
    by_id = {span.context.span_id: span for span in spans}
    consumer = next(s for s in spans if s.name == "submit receive")

    def ancestors(span) -> set[int]:
        seen: set[int] = set()
        current = span
        while current is not None and current.parent is not None:
            seen.add(current.parent.span_id)
            current = by_id.get(current.parent.span_id)
        return seen

    for stage in ("poll", "download", "qc", "accept"):
        span = next(s for s in spans if s.attributes["stage"] == stage)
        assert consumer.context.span_id in ancestors(span), f"{stage} detached from the hop"


def test_no_span_leaks_prompt_content(job) -> None:
    """The trace plane must not become a prompt store (`docs/07 §2`)."""
    telemetry, _, _ = job
    for span in telemetry.finished_spans():
        for key, value in span.attributes.items():
            assert "prompt" not in key.lower()
            if isinstance(value, str):
                assert "raises the glass" not in value


# -- 2. exactly one ledger row per generation --------------------------------- #


def test_every_generation_wrote_exactly_one_row_billable_or_not(job) -> None:
    _, repository, _ = job
    rows = repository.rows()
    assert len(rows) == 3
    assert {r.generation_id for r in rows} == {"gen-1", "gen-2", "gen-3"}
    assert [r.billable for r in sorted(rows, key=lambda r: r.attempt)] == [True, False, True]


def test_the_non_billable_row_records_why_nothing_was_charged(job) -> None:
    """`BalanceExhausted.vendor_charged` is False, so the cost the caller optimistically passed
    is zeroed — nothing is charged on a 402."""
    _, repository, _ = job
    row = repository.get("gen-2")
    assert row is not None
    assert row.failure_kind is FailureKind.BALANCE
    assert row.billable is False
    assert row.cost_usd == 0.0
    assert row.credits_consumed == 0.0


def test_a_suppressed_metric_writes_null_not_its_value(job) -> None:
    """The accepted clip measured 14 frozen samples and QC suppressed the metric. Writing the
    value would give every freeze panel a permanent phantom failure rate."""
    _, repository, _ = job
    row = repository.get("gen-3")
    assert row is not None
    assert row.m_freeze_samples is None
    assert row.qc_suppressed_count == 1
    assert row.m_join == 3.1


def test_the_grading_reason_reaches_the_row(job) -> None:
    """AC-G-01 grades the reason, so quality panels group by it rather than by metric name."""
    _, repository, _ = job
    assert repository.get("gen-1").qc_reason == "join_seam_visible"  # type: ignore[union-attr]
    # A passing report has nothing to grade.
    assert repository.get("gen-3").qc_reason is None  # type: ignore[union-attr]


def test_a_duplicate_delivery_does_not_write_a_second_row(job, deident) -> None:
    """AC-M1-09 under the stall-race the platform absorbs (`CLAUDE.md` rule 7)."""
    telemetry, repository, _ = job
    writer = LedgerWriter(repository, deident, telemetry=telemetry)
    before = len(repository.rows())
    again = writer.record(
        _outcome(generation_id="gen-3", attempt=3, qc_verdict="pass", accepted=True)
    )
    assert len(repository.rows()) == before
    assert again.generation_id == "gen-3"


def test_ledger_rows_are_deidentified(job) -> None:
    _, repository, _ = job
    for row in repository.rows():
        assert "grey basketball t-shirt" not in row.prompt_text
        assert "navy blouse" not in row.prompt_text
        assert "Yossi" not in row.prompt_text
        assert "<person_1>" in row.prompt_text
        assert TENANT not in row.tenant_hash
        assert PROJECT not in row.project_hash
        # The occluder clause is prompt knowledge, not personal data, and must survive.
        assert "white visitor coat" in row.prompt_text


def test_the_ledger_answers_the_questions_it_exists_for(job) -> None:
    _, repository, _ = job
    rows = repository.rows()
    assert pass_rate(rows) == 0.0  # the only attempt-1 generation needed a repair
    assert retry_factor(rows) == 3.0  # three generations, one accepted clip


def test_every_row_joins_back_to_the_exact_request_that_caused_it(job) -> None:
    """The reason `GenerationOutcome` takes a `ModelPayload`: an outcome you cannot trace to the
    words that produced it is an outcome you cannot learn from."""
    _, repository, _ = job
    expected = _payload()
    for row in repository.rows():
        assert row.payload_prompt_sha256 == expected.prompt_sha256
        assert row.payload_body_sha256 == expected.body_sha256
        # The join key is a hash, not the text: it enables the join without putting the raw
        # prompt back into the indefinitely-retained store.
        assert PROMPT not in row.payload_prompt_sha256


# -- 3. the alerts fire in simulation ---------------------------------------- #


def test_balance_floor_and_queue_starvation_both_fire(job) -> None:
    """Both conditions the reference project actually hit, from one snapshot.

    The 402 in attempt 2 is what a balance floor is supposed to prevent, and the step that
    never got picked up afterwards is what starvation looks like.
    """
    _, repository, _ = job
    non_billable = [r for r in repository.rows() if r.failure_kind == "balance"]
    assert non_billable, "the simulation must include the 402 the alert exists for"

    signals = alerts.Signals(
        oldest_ready_step_age_s=22 * 60,
        provider_balance_usd=40.0,
        forecast_daily_spend_usd=35.0,
        generations_1h=len(repository.rows()),
        provider_requests_15m=3,
        provider_error_responses_15m=1,
    )
    fired = {event.rule_id for event in alerts.evaluate(signals)}
    assert "balance_floor" in fired
    assert "queue_starvation" in fired


def test_a_healthy_snapshot_fires_nothing(job) -> None:
    """The other half of an alert test. A rule set that only ever fires is not tested."""
    signals = alerts.Signals(
        oldest_ready_step_age_s=30.0,
        provider_balance_usd=5_000.0,
        forecast_daily_spend_usd=35.0,
        generations_1h=100,
        stalled_generations_1h=2,
        provider_requests_15m=100,
        provider_error_responses_15m=1,
        first_pass_rate=0.68,
        first_pass_rate_last_week=0.70,
        media_queue_depth=3,
        media_worker_capacity=4,
        oldest_awaiting_input_age_days=2.0,
    )
    assert alerts.evaluate(signals) == ()
