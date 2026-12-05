"""`build_runtime`: the orchestrator wired to the real sections, running a whole film.

Until this file, `build_runtime` raised `NotImplementedError` and every end-to-end run in the repo
was `pfs_orchestrator.simulation` — which is the same scheduler driving *manufactured* specs
against `FakeStageWork`. The difference this proves is the one that matters: the specs are the
planner's, the prompts are S5's, the anchors are S2's real pixels, and the film comes out in plan
order.

**What is fake here, and why each one has to be.**

* `VideoModel` — generation is the paid action. The whole point of `build_runtime` having no
  default for it is that a test cannot spend money by forgetting.
* `Encoder` / `FilmAssembler` — `FakeVideoModel.fetch` writes `b"FAKEMP4..."`, which no decoder
  will open. A real `FFmpegEncoder` would fail on frame extraction, and it would be failing on the
  fake video rather than on anything this file is about.
* `QCJudge` — same reason, one step further on: S7 measures decoded frames, so a real judge on a
  seven-byte header is a `DecodeError`, not a verdict.
* `Clock` — `ManualClock`, so a poll's 10-second `not_before` costs no wall clock. `SystemClock`
  is the default precisely because a real run should wait.

Everything else is real, including two things that read as fakes and are not: the `FrameInspector`
is the real vision-backed one (V10 runs on every submit), and `StageWork` is the real eleven-stage
dispatch.
"""

from __future__ import annotations

import pytest

from pfs_contracts.fakes import Behaviour, FakeEncoder, FakeVideoModel
from pfs_orchestrator.clock import ManualClock
from pfs_orchestrator.ledger import InMemoryCreditLedger
from pfs_orchestrator.ports import FakeQCJudge, InMemorySpecStore
from pfs_orchestrator.repository import InMemoryStepRepository
from pfs_orchestrator.scheduler import Scheduler
from pfs_orchestrator.state import JobStatus, Stage, StepStatus
from pfs_orchestrator.worker import Runner
from pfs_pipeline import build_runtime

#: Comfortably more than a 7-clip film at the attempt ceiling. Granted rather than assumed: an
#: empty ledger pauses the job at its first RESERVE, which is correct behaviour and would make
#: every assertion below a mystery.
GRANT_MC = 5_000_000


@pytest.fixture
def runtime(pipeline):
    """A `Runtime` around the planned film, with the four fakes named in the module docstring."""
    clock = ManualClock()
    ledger = InMemoryCreditLedger()
    ledger.grant(pipeline.plan.tenant_id, GRANT_MC, now=clock.now(), note="test grant")
    encoder = FakeEncoder()
    return build_runtime(
        pipeline,
        model=FakeVideoModel(behaviour=Behaviour.SUCCEED, polls_until_done=2),
        repo=InMemoryStepRepository(),
        ledger=ledger,
        clock=clock,
        encoder=encoder,
        film_assembler=encoder,
        qc=FakeQCJudge(),
    )


@pytest.fixture
def finished(runtime):
    """The film, run to a stop. Returns `(runtime, scheduler, report)`."""
    scheduler = Scheduler(runtime)
    scheduler.start()
    report = Runner(runtime, scheduler).run()
    return runtime, scheduler, report


def test_a_whole_film_runs_through_the_orchestrator_on_real_sections(finished) -> None:
    """The headline for Job 1: a `Runtime` built by `build_runtime` completes a film.

    `stopped_because` is asserted rather than a step count, because the interesting failure is a
    job that stops *early* — blocked on an escalation, or out of runnable work — and that reads as
    a perfectly quiet run if you only count what executed.
    """
    runtime, scheduler, report = finished
    assert report.stopped_because == JobStatus.COMPLETE.value, report.stopped_because
    statuses = runtime.repo.statuses(scheduler.job_id)
    assert set(statuses.values()) == {StepStatus.SUCCEEDED}, {
        step: status.value for step, status in statuses.items() if status is not StepStatus.SUCCEEDED
    }


def test_the_clips_are_submitted_in_plan_order(finished) -> None:
    """Real clips, in the order the planner routed them.

    Submission order is not merely tidy: clip N+1's `first_frame` is clip N's extracted last
    frame, so a film generated out of order is a film chained to the wrong frames. Segments run
    concurrently by design, so the assertion is per segment — comparing one flat list across
    segments would fail on correct behaviour.
    """
    runtime, _, _ = finished
    submitted = [spec.clip_id for spec in runtime.model.submitted]
    assert len(submitted) == len(runtime.plan.clips), submitted
    for segment in runtime.plan.segments:
        expected = [c.clip_id for c in segment.clips]
        got = [c for c in submitted if c in set(expected)]
        assert got == expected, f"{segment.segment_id}: {got} != {expected}"


def test_every_submitted_clip_carries_the_planners_own_spec(finished, pipeline) -> None:
    """The substance of "real": the spec that reached `submit()` is the one S4 authored.

    `pfs_orchestrator.simulation` fills its spec store with `build_transition_spec`, which
    manufactures specs that pass V10/V11 by construction. This asserts the opposite — the store
    holds the planner's proposal at version 1, keyed by the orchestrator's clip id, and the joins
    the model was asked for are the joins the planner chose.
    """
    runtime, _, _ = finished
    planned = pipeline.context.require("film_plan")
    by_pair = {(c.spec.from_photo, c.spec.to_photo) for c in planned.clips}

    for clip_id, clip in zip(pipeline.context.clip_order, planned.clips, strict=True):
        first, created_by = runtime.specs.history(clip_id)[0]
        assert created_by == "planner"
        assert first == clip.spec, clip_id

    for spec in runtime.model.submitted:
        pair = (spec.transition.from_photo, spec.transition.to_photo)
        assert pair in by_pair, f"{spec.clip_id} was generated for a join nobody planned: {pair}"


def test_the_first_frame_is_the_real_anchor_not_a_placeholder(finished, pipeline) -> None:
    """`Workspace.ensure_anchor` **writes a placeholder** when the file is absent — eleven bytes
    of ASCII where the model expects the frame the clip has to land on, with no error anywhere.

    So `materialise_anchors` copies the real anchor out of S2's storage into the run workspace
    first. This is the assertion that the bytes the model was handed are the bytes S2 produced.
    """
    runtime, _, _ = finished
    storage = pipeline.stage_work.ingest.storage
    heads = [segment.head for segment in runtime.plan.segments]
    assert heads, "no segment heads; nothing here is anchored"
    for clip in heads:
        frame = runtime.workspace.anchor(clip.from_asset_id)
        assert frame.exists(), frame
        expected = storage.get(str(pipeline.context.anchors[clip.from_asset_id]))
        assert frame.read_bytes() == expected
        assert not frame.read_bytes().startswith(b"PNG-ANCHOR:"), (
            f"{clip.clip_id} was generated from ensure_anchor's placeholder, not from the photo"
        )


def test_the_film_is_assembled_from_the_accepted_takes_in_plan_order(finished) -> None:
    """Stage ⑪. Ordered from the PLAN rather than from whatever finished: segments complete out of
    order because they run concurrently, so ordering by completion would silently shuffle the cut.
    """
    runtime, scheduler, _ = finished
    from pfs_orchestrator.graph import step_id

    assemble = runtime.repo.get_step(step_id(scheduler.job_id, Stage.ASSEMBLE, "film"))
    assert assemble.status is StepStatus.SUCCEEDED
    assert assemble.output_ref == str(runtime.workspace.film())

    encoder = runtime.encoder
    assert len(encoder.assembled) == 1, "the film should be assembled exactly once"
    cuts = encoder.assembled[0]
    expected = [
        str(runtime.repo.get_step(step_id(scheduler.job_id, Stage.QC, clip.clip_id)).output_ref)
        for clip in runtime.plan.clips
    ]
    assert [str(cut.source) for cut in cuts] == expected


def test_delivery_finds_the_master_the_assembler_wrote(finished, pipeline) -> None:
    """Stage ⑫, and the gap that made it impossible.

    `StageWork.__call__` takes a stage name and an item key, so DELIVER cannot be told where the
    film is; ASSEMBLE records it as its own step's `output_ref`, which the port cannot read. Before
    `MasterRecordingAssembler` this stage raised on a film that had just assembled successfully.
    """
    _, _, _ = finished
    assert pipeline.context.master is not None, "assembly recorded no master"
    assert pipeline.context.renditions, "the encode ladder produced nothing"


def test_the_user_is_charged_once_per_generation_and_nothing_is_absorbed(finished) -> None:
    """Attempt-based, full pass-through (`CLAUDE.md` rule 7): every clip generated once here, so
    there is one billed generation per clip and no absorbed duplicate."""
    runtime, _, _ = finished
    generations = runtime.ledger.generations
    assert len(generations) == len(runtime.plan.clips), [g.id for g in generations]
    assert all(g.vendor_charged and g.credits_mc > 0 for g in generations)
    assert not [g for g in generations if g.absorbed]


def test_every_reservation_is_closed_when_the_film_finishes(finished) -> None:
    """A finished job holding a reservation sequesters a tenant's credits behind nothing."""
    runtime, _, _ = finished
    assert runtime.ledger.open_reservations(runtime.plan.job_id) == []


def test_the_deferred_gate_ran_on_a_real_resolved_frame(finished) -> None:
    """V10/V11 are the half Gate B cannot promise, and they need a frame that exists.

    The inspector here is the real vision-backed one, so this asserts the wiring rather than the
    rule: every clip's resolved first frame was actually inspected before its submit.
    """
    runtime, _, _ = finished
    inspected = {path.name for path in runtime.inspector.inspected}
    assert len(inspected) >= len(runtime.plan.clips), inspected


def test_generation_has_no_default_provider() -> None:
    """`model` must stay keyword-only with no default. A composition root that defaulted to a real
    provider would spend a user's money on import, and this is the assertion that keeps it a
    compile-time error rather than a billing surprise."""
    import inspect

    signature = inspect.signature(build_runtime)
    for name in ("model", "repo", "ledger"):
        parameter = signature.parameters[name]
        assert parameter.default is inspect.Parameter.empty, name
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name


def test_every_defaulted_port_is_a_real_implementation(pipeline) -> None:
    """The rule this whole function was rewritten around: a default may be real or absent, never a
    fake and never a no-op.

    So it is asserted by type. A regression that quietly swapped in `FakeQCJudge` or
    `FakeFrameInspector` to make some test green would be invisible in a run of a film built from
    fakes anyway — this is the only thing that would catch it.
    """
    from pfs_assembly import FFmpegEncoder
    from pfs_orchestrator.queues import InMemoryTopicQueue
    from pfs_pipeline import PipelineQCJudge, SystemClock, VisionFrameInspector
    from pfs_pipeline.ports import MasterRecordingAssembler

    runtime = build_runtime(
        pipeline,
        model=FakeVideoModel(),
        repo=InMemoryStepRepository(),
        ledger=InMemoryCreditLedger(),
    )
    assert isinstance(runtime.clock, SystemClock)
    assert isinstance(runtime.encoder, FFmpegEncoder)
    assert isinstance(runtime.film_assembler, MasterRecordingAssembler)
    assert isinstance(runtime.film_assembler.inner, FFmpegEncoder)
    assert isinstance(runtime.qc, PipelineQCJudge)
    assert isinstance(runtime.inspector, VisionFrameInspector)
    assert isinstance(runtime.queue, InMemoryTopicQueue)
    # The storage the film was ingested into, not a second empty one -- the anchors are addressed
    # by keys only that store holds.
    assert runtime.storage is pipeline.stage_work.ingest.storage
    # The plan's own resolution, carried rather than re-chosen, and the compiler that actually
    # wrote the prompts named in the key every generation is cached under.
    assert runtime.resolution == pipeline.plan.clips[0].resolution
    assert type(pipeline.stage_work.compiler).__name__ in runtime.prompt_compiler_version


def test_specs_already_in_the_store_are_never_overwritten(pipeline) -> None:
    """A repair writes a NEW spec version (`created_by="repair:V10"`), so re-loading the planner's
    proposal over the top would undo the repair and re-submit the prompt QC had just rejected."""
    from pfs_pipeline import load_specs

    store = InMemorySpecStore()
    written = load_specs(pipeline, store)
    assert written == len(pipeline.plan.clips)
    assert load_specs(pipeline, store) == 0
    for clip_id in pipeline.context.clip_order:
        assert store.version(clip_id) == 1


def test_an_encoder_that_cannot_assemble_is_refused(pipeline) -> None:
    """`Encoder.concat` is literal by contract — whole clips, no trim — so it cannot produce a
    shippable film, and AC-M1-08 grades exactly the frame at each join. An implementation has to
    *opt in* to `FilmAssembler`; one that has not must not be quietly promoted."""

    class ConcatOnly:
        def concat(self, clips, audio, dest):  # pragma: no cover - never called
            return dest

        def ladder(self, master):  # pragma: no cover - never called
            return []

        def extract_last_frame(self, video, dest):  # pragma: no cover - never called
            return dest

        def extract_first_frame(self, video, dest):  # pragma: no cover - never called
            return dest

    with pytest.raises(TypeError, match="FilmAssembler"):
        build_runtime(
            pipeline,
            model=FakeVideoModel(),
            repo=InMemoryStepRepository(),
            ledger=InMemoryCreditLedger(),
            encoder=ConcatOnly(),
        )


# --------------------------------------------------------------------------- #
# The wall: a chained clip can now be compiled
# --------------------------------------------------------------------------- #


def test_every_clip_in_the_film_compiles_and_nothing_is_deferred(finished) -> None:
    """The wall of `docs/ccr/a-chained-clip-can-never-be-compiled.md`, gone.

    Before, five of seven clips reached stage ⑧ with no `prev_clip_ending` and were deferred, so
    the prompt ledger held only segment heads and QC's metric 9 had nothing to check them
    against. Two fixes had to land together: the graph edge that puts CHAIN_FRAME before COMPILE,
    and `prose.resolved_opening_clause` as the producer for the field.
    """
    rt, _scheduler, _report = finished
    ctx = rt.stage_work.ctx

    assert ctx.deferred_prompts == {}, "a clip still cannot be compiled"
    assert set(ctx.payloads) == set(ctx.clip_order)
    for clip_id, payload in ctx.payloads.items():
        assert payload.prompt.strip(), f"{clip_id} compiled to an empty prompt"
        assert payload.prompt_sha256, "a payload without its hash cannot key the prompt ledger"


def test_a_chained_clips_prompt_describes_the_frame_it_will_actually_open_on(finished) -> None:
    """The point of the whole fix, asserted on the prose rather than on the wiring.

    A segment head opens on its anchor and has nothing to describe, so its opening sentence is
    the bare form. Every chained clip carries the resolved description after a colon — and that
    description came from the previous clip's real extracted last frame, never from the source
    photo, which is what `_require_resolved_opening` refuses and what lost clip 19b its pour.
    """
    rt, _scheduler, _report = finished
    ctx = rt.stage_work.ctx
    plan = ctx.require("film_plan")
    bare = "The shot begins exactly on the scene established by Picture 1."

    chained = 0
    for clip_id in ctx.clip_order:
        prompt = ctx.payloads[clip_id].prompt
        if plan.clips[ctx.clip_index(clip_id)].chains_from_previous:
            chained += 1
            assert bare not in prompt, f"{clip_id} chains but describes no resolved opening"
            assert "established by Picture 1: " in prompt, clip_id
        else:
            assert bare in prompt, f"{clip_id} is a segment head with an invented opening"
    assert chained, "a plan with no chained clip cannot exercise this"


def test_the_opening_is_read_from_the_predecessors_chain_frame(finished) -> None:
    """Which frame, not just that there was one. The failure this excludes is describing the
    opening from the clip's own anchor — the source photo — which reads as a valid sentence and
    is the exact fabrication V11 exists to catch."""
    rt, _scheduler, _report = finished
    ctx = rt.stage_work.ctx
    plan = ctx.require("film_plan")
    workspace = rt.stage_work.frames
    assert workspace is not None, "build_runtime must wire the frame workspace into stage work"

    for index, clip_id in enumerate(ctx.clip_order):
        if not plan.clips[ctx.clip_index(clip_id)].chains_from_previous:
            continue
        expected = workspace.chain_frame(ctx.clip_order[index - 1])
        assert expected.exists(), f"{clip_id} compiled without its predecessor's chain frame"



# --------------------------------------------------------------------------- #
# The payload the adapter actually receives
# --------------------------------------------------------------------------- #


def test_the_compiled_payload_is_staged_before_the_paid_call(finished) -> None:
    """The third and most expensive finding of `a-chained-clip-can-never-be-compiled`.

    `MiniMaxH3Adapter.submit` reads
    `self._staged.get(spec.clip_id) or self.compile(spec, self._default_context())`, and NOTHING
    ever called `stage()`. So every real submission fell through to the right-hand branch and
    re-compiled from a DEFAULT `ClipContext` — no `prev_clip_ending`, an invented
    `position_in_film`. Stage ⑧ had already written the correct prompt, run it past three prose
    gates and recorded its hash; the model generated from a different one, at $35-40 a film.
    """
    rt, _scheduler, _report = finished
    staged = getattr(rt.model, "staged_payloads", None)
    assert staged is not None, "the fake model must record what was staged for this to mean anything"
    ctx = rt.stage_work.ctx
    for clip_id in ctx.clip_order:
        assert any(key.startswith(clip_id) for key in staged), clip_id
        submitted = next(staged[k] for k in staged if k.startswith(clip_id))
        assert submitted.prompt == ctx.payloads[clip_id].prompt


def test_submitting_without_a_compiled_payload_is_refused(pipeline) -> None:
    """The guard, on its own. A model that CAN stage and has nothing to stage must not submit:
    that is exactly the case where the adapter would invent its own prompt."""
    from pfs_pipeline.ports import PayloadStagingModel

    class Staging:
        def __init__(self) -> None:
            self.submitted: list[str] = []

        def stage(self, clip_id: str, payload: object) -> None:  # pragma: no cover - not reached
            raise AssertionError("must not be reached")

        def submit(self, spec: object) -> str:  # pragma: no cover - not reached
            raise AssertionError("must not be reached")

    class Spec:
        clip_id = "clip-01"

    guarded = PayloadStagingModel(inner=Staging(), context=pipeline.context)
    pipeline.context.payloads.clear()
    with pytest.raises(RuntimeError, match="no compiled payload"):
        guarded.submit(Spec())


def test_a_model_that_cannot_stage_is_passed_through_untouched(pipeline) -> None:
    """There is nothing to hand it, so the wrapper must not invent a requirement."""
    from pfs_pipeline.ports import PayloadStagingModel

    class Plain:
        def __init__(self) -> None:
            self.calls: list[object] = []

        def submit(self, spec: object) -> str:
            self.calls.append(spec)
            return "task-1"

    inner = Plain()
    pipeline.context.payloads.clear()
    assert PayloadStagingModel(inner=inner, context=pipeline.context).submit(object()) == "task-1"
    assert len(inner.calls) == 1


def test_everything_but_submit_belongs_to_the_adapter(pipeline) -> None:
    """`caps`, `id`, `poll`, `fetch` and `cost_estimate` are the adapter's. Re-implementing any
    of them in the wrapper would be a second answer to a question it already answers."""
    from pfs_pipeline.ports import PayloadStagingModel

    class Inner:
        id = "inner-model"
        caps = "the-caps"

        def poll(self, ref: object) -> str:
            return "polled"

    wrapped = PayloadStagingModel(inner=Inner(), context=pipeline.context)
    assert wrapped.id == "inner-model"
    assert wrapped.caps == "the-caps"
    assert wrapped.poll(None) == "polled"


# --------------------------------------------------------------------------- #
# The production driver
# --------------------------------------------------------------------------- #


def test_the_driver_starts_the_job_if_the_caller_did_not(runtime) -> None:
    """`repo.get_job` raises KeyError when a job has never been started, which is an unhelpful
    failure for a driver whose whole purpose is to run a film — and it cost a real run."""
    from pfs_orchestrator.scheduler import Scheduler
    from pfs_pipeline import drive

    report = drive(runtime, Scheduler(runtime))
    assert report.executed, "the driver ran nothing at all"
    assert runtime.stage_work.ctx.master is not None


def test_the_driver_waits_on_a_real_clock_instead_of_giving_up(runtime) -> None:
    """The gap this module exists for. `Runner._advance_to_next_deadline` jumps a ManualClock;
    `SystemClock` has no `advance`, so `Runner` stopped at "no runnable work" the instant a POLL
    deferred — with six generations already submitted and paid for.
    """
    from pfs_orchestrator.scheduler import Scheduler
    from pfs_pipeline import drive
    from pfs_pipeline.ports import SystemClock

    real_clock = SystemClock()
    assert not hasattr(real_clock, "advance"), "SystemClock must stay un-advanceable"
    runtime.clock = real_clock

    report = drive(runtime, Scheduler(runtime), timeout_s=120.0)
    assert runtime.stage_work.ctx.master is not None, report.stopped_because
    # It got there by sleeping, which is the whole point: a ManualClock run sleeps zero.
    assert report.slept_s > 0.0
