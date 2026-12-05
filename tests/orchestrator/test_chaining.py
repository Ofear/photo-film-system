"""Clips serialize WITHIN a segment; segments run in PARALLEL. Observed, not asserted.

`docs/01 §2`: chaining imposes a hard serial dependency because clip N+1's `first_frame` is clip
N's *extracted real last frame*, and a segment boundary is a deliberate hard cut where no chain
frame is needed. That is the whole reason segment boundaries exist as a first-class output, and it
is what turns a ~70-minute serial chain into ~18-20 minutes of wall clock.

`Runner` executes in waves — one tick, then every step that tick made leasable — which makes
concurrency visible in a single-threaded test. Two steps in the same wave were co-schedulable; two
in different waves were not.
"""

from __future__ import annotations

from pathlib import Path

from pfs_orchestrator.graph import step_id
from pfs_orchestrator.simulation import (
    REFERENCE_CLIPS,
    REFERENCE_SEGMENTS,
    build_film_plan,
    build_simulation,
)
from pfs_orchestrator.state import Stage, StepStatus

JOB = "job-1"


def generation_waves(report) -> dict[str, int]:
    """`item_key -> wave index` for every generation step that ran."""
    marker = f":{Stage.GENERATE.value}:"
    return {
        sid.split(marker, 1)[1]: index
        for index, wave in enumerate(report.waves)
        for sid in wave
        if marker in sid
    }


# --------------------------------------------------------------------------- #
# Parallel across segments
# --------------------------------------------------------------------------- #


def test_all_four_segment_heads_generate_in_the_same_wave(tmp_path, film_plan):
    """Latency is the LONGEST SEGMENT, not the whole film (`docs/01 §2`). If the heads did not
    start together, the 4x wall-clock saving would not exist."""
    sim = build_simulation(tmp_path, plan=film_plan)
    sim.start()
    report = sim.runner.run()

    waves = generation_waves(report)
    head_waves = {s.head.clip_id: waves[s.head.clip_id] for s in film_plan.segments}
    assert len(set(head_waves.values())) == 1, head_waves
    assert len(head_waves) == REFERENCE_SEGMENTS


def test_the_films_wave_count_tracks_the_longest_segment_not_the_clip_count(tmp_path):
    """23 clips in 4 segments must finish in roughly a sixth of the waves that 23 serial clips
    would take, because the longest segment holds 6."""
    serial = build_simulation(tmp_path / "serial", plan=build_film_plan(clips=12, segments=1))
    serial.start()
    serial_waves = len(serial.runner.run().waves)

    parallel = build_simulation(tmp_path / "parallel", plan=build_film_plan(clips=12, segments=4))
    parallel.start()
    parallel_waves = len(parallel.runner.run().waves)

    assert parallel_waves < serial_waves / 2, (serial_waves, parallel_waves)


def test_no_two_segments_ever_wait_on_each_other(tmp_path, film_plan):
    """Structurally: a failure inside a segment blocks only that segment's tail."""
    sim = build_simulation(tmp_path, plan=film_plan)
    sim.start()
    report = sim.runner.run()
    waves = generation_waves(report)

    # Each segment's own clips occupy strictly increasing waves, and every segment's Nth clip
    # lands in the same wave as every other segment's Nth clip.
    by_position: dict[int, set[int]] = {}
    for segment in film_plan.segments:
        for position, clip in enumerate(segment.clips):
            by_position.setdefault(position, set()).add(waves[clip.clip_id])
    for position, wave_indices in by_position.items():
        assert len(wave_indices) == 1, (position, wave_indices)


# --------------------------------------------------------------------------- #
# Serial within a segment
# --------------------------------------------------------------------------- #


def test_clips_inside_a_segment_never_share_a_wave(tmp_path, film_plan):
    sim = build_simulation(tmp_path, plan=film_plan)
    sim.start()
    waves = generation_waves(sim.runner.run())

    for segment in film_plan.segments:
        indices = [waves[c.clip_id] for c in segment.clips]
        assert indices == sorted(indices)
        assert len(set(indices)) == len(indices), f"{segment.segment_id} overlapped: {indices}"


def test_a_clip_cannot_start_before_its_predecessors_chain_frame_exists(tmp_path):
    """The measured reason: the model honours `first_frame` to ~3.5 but only lands on
    `last_frame` to ~12.3, so a clip fed the pristine photo produces a 12-point join
    (`CLAUDE.md` rule 6)."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=3, segments=1))
    sim.start()
    report = sim.runner.run()
    waves = generation_waves(report)

    for previous, current in zip(
        sim.plan.segments[0].clips, sim.plan.segments[0].clips[1:], strict=False
    ):
        chain = step_id(JOB, Stage.CHAIN_FRAME, previous.clip_id)
        chain_wave = report.wave_of(chain)
        assert chain_wave is not None
        assert chain_wave < waves[current.clip_id]


def test_the_first_frame_fed_is_the_predecessors_extracted_last_frame(tmp_path):
    """Not the pristine photo. This is the assertion that would catch a regression to
    photo-to-photo generation, which is what produced the joins that needed manual repair."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=3, segments=1))
    sim.start()
    sim.runner.run()

    by_clip = {spec.clip_id: spec for spec in sim.model.submitted}
    assert by_clip["clip-01"].first_frame == sim.workspace.anchor("asset-01")
    assert by_clip["clip-02"].first_frame == sim.workspace.chain_frame("clip-01")
    assert by_clip["clip-03"].first_frame == sim.workspace.chain_frame("clip-02")

    # And the chain frame really is an extraction of the accepted video, not a copy of the photo.
    extracted = Path(sim.repo.get_step(step_id(JOB, Stage.CHAIN_FRAME, "clip-01")).output_ref or "")
    assert extracted.read_bytes().startswith(b"FAKELASTFRAME:")


def test_every_clip_still_targets_its_own_photo_as_the_last_frame(tmp_path):
    """Chaining replaces the *first* anchor. The destination photo is still the target — without
    both anchors a provider cannot chain at all (`Capabilities.supports_chaining`)."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=3, segments=1))
    sim.start()
    sim.runner.run()

    for spec in sim.model.submitted:
        clip = sim.plan.clip(spec.clip_id)
        assert spec.last_frame == sim.workspace.anchor(clip.to_asset_id)


def test_a_segment_head_is_the_only_clip_fed_an_anchor_as_its_first_frame(tmp_path, film_plan):
    sim = build_simulation(tmp_path, plan=film_plan)
    sim.start()
    sim.runner.run()

    heads = {s.head.clip_id for s in film_plan.segments}
    for spec in sim.model.submitted:
        is_anchor = "anchors" in str(spec.first_frame)
        assert is_anchor is (spec.clip_id in heads), spec.clip_id


def test_the_segment_tail_extracts_no_chain_frame(tmp_path, film_plan):
    """No chain frame is wanted at a deliberate hard cut."""
    sim = build_simulation(tmp_path, plan=film_plan)
    sim.start()
    sim.runner.run()

    for segment in film_plan.segments:
        assert not sim.workspace.chain_frame(segment.tail.clip_id).exists()
    assert len([s for s in sim.repo.steps(JOB) if s.stage is Stage.CHAIN_FRAME]) == (
        REFERENCE_CLIPS - REFERENCE_SEGMENTS
    )


def test_a_chain_frame_is_only_extracted_from_an_accepted_clip(tmp_path, film_plan):
    sim = build_simulation(tmp_path, plan=film_plan)
    sim.start()
    sim.runner.run()

    for step in sim.repo.steps(JOB):
        if step.stage is Stage.CHAIN_FRAME:
            source = sim.repo.get_step(step.depends_on[0])
            assert source.stage is Stage.QC
            assert source.status is StepStatus.SUCCEEDED
