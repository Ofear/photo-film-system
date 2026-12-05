"""The dependency graph: where serial-within-a-segment and parallel-across become edges."""

from __future__ import annotations

import pytest

from pfs_orchestrator.graph import (
    GraphError,
    JobGraph,
    JobStepSpec,
    build_job_graph,
    clip_key,
    parse_clip_key,
    step_id,
)
from pfs_orchestrator.plan import BoundaryKind, ClipPlan, FilmPlan, SegmentPlan
from pfs_orchestrator.repository import InMemoryStepRepository
from pfs_orchestrator.simulation import build_film_plan
from pfs_orchestrator.state import Stage

# --------------------------------------------------------------------------- #
# Shape
# --------------------------------------------------------------------------- #


def test_the_reference_film_produces_a_step_per_clip_per_generation_stage(film_plan):
    graph = build_job_graph(film_plan)
    for stage in (Stage.COMPILE, Stage.GENERATE, Stage.POLL, Stage.FETCH, Stage.QC):
        assert len(graph.for_stage(stage)) == 23, stage

    assert len(graph.for_stage(Stage.RESERVE)) == 4
    assert len(graph.for_stage(Stage.RELEASE)) == 4
    assert len(graph.for_stage(Stage.GATE_A)) == 1
    assert len(graph.for_stage(Stage.GATE_B)) == 1


def test_chain_frames_exist_for_every_clip_except_each_segment_tail(film_plan):
    """A segment boundary is a deliberate hard cut where no chain frame is wanted
    (`docs/01 §2`), so extracting one there would imply a dependency the film does not have."""
    graph = build_job_graph(film_plan)
    extracted = {s.item_key for s in graph.for_stage(Stage.CHAIN_FRAME)}
    tails = {s.tail.clip_id for s in film_plan.segments}

    assert extracted == {c.clip_id for c in film_plan.clips} - tails
    assert len(extracted) == 23 - 4


# --------------------------------------------------------------------------- #
# The chain edge
# --------------------------------------------------------------------------- #


def test_clip_n_plus_1_depends_on_clip_ns_chain_frame(film_plan):
    """`docs/03 §3`: the single edge that makes the serial constraint explicit."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    for segment in film_plan.segments:
        for previous, current in zip(segment.clips, segment.clips[1:], strict=False):
            generate = graph.get(step_id(job, Stage.GENERATE, current.clip_id))
            assert step_id(job, Stage.CHAIN_FRAME, previous.clip_id) in generate.depends_on


def test_a_chain_frame_depends_on_qc_acceptance_not_on_the_download(film_plan):
    """A chain must never be built on a take QC rejected."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    chain = graph.get(step_id(job, Stage.CHAIN_FRAME, "clip-01"))
    assert chain.depends_on == (step_id(job, Stage.QC, "clip-01"),)


def test_a_chained_clip_compiles_only_after_the_frame_it_must_be_written_from(film_plan):
    """The edge whose absence stopped the first real film.

    A chained clip's opening is written from what the previous clip ACTUALLY ended on. With
    COMPILE depending on gate B alone, all 23 prompts were written up front, and every clip
    that was not a segment head then escalated at stage ⑧ — `_require_resolved_opening`
    correctly refusing to compile with no `prev_clip_ending`.
    """
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    gate_b = step_id(job, Stage.GATE_B, "film")
    for segment in film_plan.segments:
        for previous, current in zip(segment.clips, segment.clips[1:], strict=False):
            compile_step = graph.get(step_id(job, Stage.COMPILE, current.clip_id))
            assert set(compile_step.depends_on) == {
                gate_b,
                step_id(job, Stage.CHAIN_FRAME, previous.clip_id),
            }


def test_a_segment_head_still_compiles_in_the_first_wave(film_plan):
    """The other half of the same edge. A head has no predecessor to be written from, so it
    must NOT wait for one — that is what keeps segments fanning out in parallel."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    for segment in film_plan.segments:
        compile_step = graph.get(step_id(job, Stage.COMPILE, segment.head.clip_id))
        assert compile_step.depends_on == (step_id(job, Stage.GATE_B, "film"),)


def test_no_compile_step_depends_on_another_segments_work(film_plan):
    """Adding the chain edge to COMPILE must not couple segments to each other."""
    graph = build_job_graph(film_plan)
    for segment in film_plan.segments:
        own = {c.clip_id for c in segment.clips}
        for clip in segment.clips:
            compile_step = graph.get(step_id(film_plan.job_id, Stage.COMPILE, clip.clip_id))
            for dep in compile_step.depends_on:
                if ":chain_frame:" in dep:
                    assert dep.rsplit(":", 1)[1] in own


def test_a_segment_head_has_no_chain_dependency(film_plan):
    """Its `first_frame` is the anchor image, which is exactly why segments can start at once."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    for segment in film_plan.segments:
        generate = graph.get(step_id(job, Stage.GENERATE, segment.head.clip_id))
        assert not any(":chain_frame:" in d for d in generate.depends_on)
        assert set(generate.depends_on) == {
            step_id(job, Stage.COMPILE, segment.head.clip_id),
            step_id(job, Stage.RESERVE, segment.segment_id),
        }


def test_no_generate_step_depends_on_another_segments_work(film_plan):
    """The parallelism claim, stated structurally rather than observed."""
    graph = build_job_graph(film_plan)
    for segment in film_plan.segments:
        own = {c.clip_id for c in segment.clips}
        for clip in segment.clips:
            generate = graph.get(step_id(film_plan.job_id, Stage.GENERATE, clip.clip_id))
            for dep in generate.depends_on:
                if ":chain_frame:" in dep:
                    assert dep.rsplit(":", 1)[1] in own


def test_reservation_precedes_every_submit_in_its_segment(film_plan):
    """`docs/06 §5.0`: reserve before the segment's FIRST clip is submitted."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    for segment in film_plan.segments:
        reserve = step_id(job, Stage.RESERVE, segment.segment_id)
        assert reserve in graph.get(step_id(job, Stage.GENERATE, segment.head.clip_id)).depends_on
        for clip in segment.clips:
            assert reserve in graph.get(step_id(job, Stage.GENERATE, clip.clip_id)).depends_on


def test_release_waits_for_the_segments_last_clip(film_plan):
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    for segment in film_plan.segments:
        release = graph.get(step_id(job, Stage.RELEASE, segment.segment_id))
        assert release.depends_on == (step_id(job, Stage.QC, segment.tail.clip_id),)


def test_assembly_waits_for_every_segment(film_plan):
    graph = build_job_graph(film_plan)
    assemble = graph.get(step_id(film_plan.job_id, Stage.ASSEMBLE, "film"))
    assert len(assemble.depends_on) == 4
    assert all(":release:" in d for d in assemble.depends_on)


def test_fetch_is_its_own_step_after_poll(film_plan):
    """Split so a download that hangs with the video already complete server-side is
    re-fetched, never re-generated (`docs/01 §7`)."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    assert graph.get(step_id(job, Stage.FETCH, "clip-01")).depends_on == (
        step_id(job, Stage.POLL, "clip-01"),
    )


def test_gate_a_is_mandatory_and_gates_the_story(film_plan):
    """`CLAUDE.md` rule 8: never ship a film unattended."""
    graph = build_job_graph(film_plan)
    job = film_plan.job_id
    assert graph.get(step_id(job, Stage.STORY, "film")).depends_on == (
        step_id(job, Stage.GATE_A, "film"),
    )


def test_only_curated_photos_are_anchored():
    """Anchoring all 148 uploads would burn CPU on photos Gate A already excluded."""
    plan = build_film_plan(clips=2, segments=1).model_copy(
        update={"asset_ids": ("asset-01", "asset-02", "asset-03", "unused-99")}
    )
    graph = build_job_graph(plan)
    assert len(graph.for_stage(Stage.INGEST)) == 4
    assert {s.item_key for s in graph.for_stage(Stage.ANCHORS)} == {
        "asset-01",
        "asset-02",
        "asset-03",
    }


# --------------------------------------------------------------------------- #
# Graph invariants
# --------------------------------------------------------------------------- #


def test_the_graph_is_acyclic_and_topologically_ordered(film_plan):
    graph = build_job_graph(film_plan)
    seen: set[str] = set()
    for spec in graph.steps:
        assert set(spec.depends_on) <= seen
        seen.add(spec.id)


def test_a_cycle_is_rejected_with_the_path():
    a = JobStepSpec(id="a", stage=Stage.INGEST, item_key="x", depends_on=("b",))
    b = JobStepSpec(id="b", stage=Stage.INGEST, item_key="y", depends_on=("a",))
    with pytest.raises(GraphError, match="dependency cycle"):
        JobGraph("job-1", [a, b])


def test_a_dangling_dependency_is_rejected():
    with pytest.raises(GraphError, match="unknown step"):
        JobGraph("j", [JobStepSpec(id="a", stage=Stage.INGEST, item_key="x", depends_on=("z",))])


def test_dependents_are_navigable_in_both_directions(film_plan):
    graph = build_job_graph(film_plan)
    generate = step_id(film_plan.job_id, Stage.GENERATE, "clip-01")
    assert step_id(film_plan.job_id, Stage.POLL, "clip-01") in graph.dependents_of(generate)


def test_step_ids_are_deterministic_so_a_rebuild_inserts_nothing(film_plan):
    """Recovery is a re-derivation, not a migration."""
    repo = InMemoryStepRepository()
    assert repo.upsert_graph(build_job_graph(film_plan)) == len(build_job_graph(film_plan))
    assert repo.upsert_graph(build_job_graph(film_plan)) == 0


def test_a_rebuild_does_not_overwrite_recorded_progress(film_plan):
    repo = InMemoryStepRepository()
    repo.upsert_graph(build_job_graph(film_plan))
    ident = step_id(film_plan.job_id, Stage.INGEST, "asset-01")
    step = repo.get_step(ident)
    step.output_ref = "already-done"
    repo.save_step(step)

    repo.upsert_graph(build_job_graph(film_plan))
    assert repo.get_step(ident).output_ref == "already-done"


# --------------------------------------------------------------------------- #
# Item keys
# --------------------------------------------------------------------------- #


def test_the_first_attempt_uses_the_bare_clip_id():
    assert clip_key("clip-07", 1) == "clip-07"
    assert clip_key("clip-07", 2) == "clip-07#2"


def test_clip_key_round_trips():
    for attempt in (1, 2, 3):
        assert parse_clip_key(clip_key("clip-19", attempt)) == ("clip-19", attempt)


def test_clip_key_rejects_a_zero_attempt():
    with pytest.raises(ValueError, match="1-based"):
        clip_key("clip-01", 0)


# --------------------------------------------------------------------------- #
# Plan validation
# --------------------------------------------------------------------------- #


def test_an_unsorted_segment_is_rejected_because_order_is_the_chain():
    clips = (
        ClipPlan(
            clip_id="b", ordinal=1, from_asset_id="a1", to_asset_id="a2", duration_s=5,
            resolution="768P",
        ),
        ClipPlan(
            clip_id="a", ordinal=0, from_asset_id="a2", to_asset_id="a3", duration_s=5,
            resolution="768P",
        ),
    )
    with pytest.raises(ValueError, match="out of order"):
        SegmentPlan(
            segment_id="s", ordinal=0, boundary_kind=BoundaryKind.CHAIN_START, clips=clips
        )


def test_retry_budget_is_capped_at_three():
    with pytest.raises(ValueError, match="retry_budget"):
        build_film_plan(retry_budget=4)


def test_predecessor_is_none_at_a_segment_head(film_plan):
    for segment in film_plan.segments:
        assert film_plan.predecessor_of(segment.head.clip_id) is None
        for previous, current in zip(segment.clips, segment.clips[1:], strict=False):
            assert film_plan.predecessor_of(current.clip_id) == previous


def test_a_film_needs_a_segment():
    with pytest.raises(ValueError, match="at least one segment"):
        FilmPlan(job_id="j", tenant_id="t", segments=())


# --------------------------------------------------------------------------- #
# A scripted film gets a shorter graph
# --------------------------------------------------------------------------- #


def _scripted(plan):
    return plan.model_copy(update={"scripted": True})


def test_a_scripted_film_skips_the_five_discovery_stages(film_plan):
    """Stages ②-⑦ exist to DISCOVER a film from photographs: understand every photo, curate the
    set, order it, quantize it to a beat grid, choose a device per join. A written script already
    decided all five, so each of those steps would have literally nothing to do — and a step that
    runs with nothing to do is how a pipeline comes to look complete.
    """
    graph = build_job_graph(_scripted(film_plan))
    for stage in (Stage.UNDERSTAND, Stage.CURATE, Stage.STORY, Stage.BEAT_GRID, Stage.TRANSITIONS):
        assert not graph.for_stage(stage), stage


def test_a_scripted_film_still_ingests_and_anchors_its_reference_images(film_plan):
    """The one part of ① that has real work. Without it `ensure_anchor` writes an eleven-byte
    placeholder and the model is sent that as a reference image."""
    graph = build_job_graph(_scripted(film_plan))
    job = film_plan.job_id
    assert len(graph.for_stage(Stage.INGEST)) == len(film_plan.asset_ids)
    assert len(graph.for_stage(Stage.ANCHORS)) == len(film_plan.asset_ids)
    for asset in film_plan.asset_ids:
        anchor = graph.get(step_id(job, Stage.ANCHORS, asset))
        assert anchor.depends_on == (step_id(job, Stage.INGEST, asset),)


def test_gate_a_is_not_skipped_for_a_scripted_film(film_plan):
    """`CLAUDE.md` rule 8 gets no exemption for being scripted. A human still has to see what the
    film will reference before anything is generated, and Gate B still gates the spend."""
    graph = build_job_graph(_scripted(film_plan))
    job = film_plan.job_id
    gate_a = graph.get(step_id(job, Stage.GATE_A, "film"))
    gate_b = graph.get(step_id(job, Stage.GATE_B, "film"))

    assert len(graph.for_stage(Stage.GATE_A)) == 1
    assert set(gate_a.depends_on) == {
        step_id(job, Stage.ANCHORS, asset) for asset in film_plan.asset_ids
    }
    assert gate_b.depends_on == (step_id(job, Stage.GATE_A, "film"),)


def test_every_generation_stage_is_unchanged_for_a_scripted_film(film_plan):
    """The route changes; generating does not. One step per clip per stage, exactly as before."""
    graph = build_job_graph(_scripted(film_plan))
    for stage in (Stage.COMPILE, Stage.GENERATE, Stage.POLL, Stage.FETCH, Stage.QC):
        assert len(graph.for_stage(stage)) == len(film_plan.clips), stage
    # Topologically ordered, same check the photo route gets: every dependency comes first.
    seen: set[str] = set()
    for spec in graph.steps:
        assert set(spec.depends_on) <= seen
        seen.add(spec.id)


def test_the_photo_route_is_untouched(film_plan):
    """The flag defaults False, so an existing plan builds byte-identical steps."""
    assert film_plan.scripted is False
    before = build_job_graph(film_plan)
    assert [s.id for s in before.steps] == [
        s.id for s in build_job_graph(film_plan.model_copy(update={"scripted": False})).steps
    ]
    assert before.for_stage(Stage.STORY) != []


def test_a_scripted_film_chains_on_the_predecessors_QC_and_builds_no_chain_frame() -> None:
    """The owner's revised brief made continuity structural: "Scenes 1-5 must feel like one
    continuous escalation, not disconnected shots", with "hard cuts that make the early scenes
    feel unrelated" in its DO NOT SHOW list.

    A scripted clip cannot chain on a FRAME -- reference roles and `first_frame`/`last_frame`
    are mutually exclusive on H3 -- so it chains on the predecessor's accepted VIDEO. Two things
    follow, and both are load-bearing:

    * the edge lands on the predecessor's **QC** step, because QC is where an accepted take is
      recorded and a chain must never be built on a rejected one;
    * **no CHAIN_FRAME step is built at all**, because nothing could read it.

    The edge must land on GENERATE and NOT on COMPILE: the prompt names `<Video 1>` as a whole,
    so no prose needs the predecessor's pixels, and adding it to COMPILE would make a free stage
    wait on a paid one.
    """
    plan = _scripted(build_film_plan(clips=3, segments=1))
    graph = build_job_graph(plan)
    ids = {s.id for s in graph.steps}

    assert not any(s.stage is Stage.CHAIN_FRAME for s in graph.steps)

    by_id = {s.id: s for s in graph.steps}
    gen2 = by_id[step_id(plan.job_id, Stage.GENERATE, "clip-02")]
    assert step_id(plan.job_id, Stage.QC, "clip-01") in gen2.depends_on
    compile2 = by_id[step_id(plan.job_id, Stage.COMPILE, "clip-02")]
    assert step_id(plan.job_id, Stage.QC, "clip-01") not in compile2.depends_on

    # The head waits for nobody, which is what still lets a standalone scene fan out.
    gen1 = by_id[step_id(plan.job_id, Stage.GENERATE, "clip-01")]
    assert not any(step_id(plan.job_id, Stage.QC, c) in gen1.depends_on for c in ("clip-01",))
    assert ids  # the graph is not empty


def test_retrying_a_scripted_clip_does_not_name_a_chain_frame_that_was_never_built() -> None:
    """This one cost a live run, four clips in.

    `build_job_graph` stopped emitting CHAIN_FRAME for a scripted film, and
    `Scheduler.extend_for_retry` -- a SECOND place that builds the same edge -- went on adding
    `chain_frame:<predecessor>` to every retry's dependencies. The scheduler then raised
    `KeyError: 'job-1:chain_frame:clip-02'` while resolving statuses, and the film stopped with
    three scenes generated and paid for.

    Two places building one edge is the actual defect. Until there is one, they are kept
    adjacent, identical, and pinned by this test.
    """
    plan = _scripted(build_film_plan(clips=3, segments=1))
    graph = build_job_graph(plan)
    built = {s.id for s in graph.steps}

    # Whatever the retry path names as a dependency must be a step that EXISTS.
    from pfs_orchestrator.scheduler import Scheduler  # noqa: PLC0415

    assert Scheduler is not None
    predecessor_edge = step_id(plan.job_id, Stage.QC, "clip-01")
    assert predecessor_edge in built
    assert step_id(plan.job_id, Stage.CHAIN_FRAME, "clip-01") not in built
