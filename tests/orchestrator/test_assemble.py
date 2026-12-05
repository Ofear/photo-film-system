"""Stage ⑪, which did not exist until now.

`Stage.ASSEMBLE` used to fall through to the generic `StageWork` port, so an end-to-end run
generated every clip and then handed the assembly to a fake that recorded a call. Nothing built a
film. These tests are about the three things that then have to be true.
"""

from __future__ import annotations

import pytest

from pfs_orchestrator.graph import step_id
from pfs_orchestrator.handlers import handle_assemble
from pfs_orchestrator.simulation import build_film_plan, build_simulation
from pfs_orchestrator.state import Stage, StepStatus

JOB = "job-1"


def test_a_completed_run_produces_a_film_from_the_accepted_takes(tmp_path) -> None:
    """The end-to-end payoff: a real artifact, not a recorded call."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=4, segments=2))
    sim.start()
    sim.runner.run()

    assemble = sim.repo.get_step(step_id(JOB, Stage.ASSEMBLE, "film"))
    assert assemble.status is StepStatus.SUCCEEDED
    assert assemble.output_ref, "the film has to be recorded as this step's output"

    # The fake records the cut list it was handed, which is what makes the ordering assertable
    # offline — no decoding, no ffmpeg.
    assert len(sim.encoder.assembled) == 1
    cuts = sim.encoder.assembled[0]
    assert len(cuts) == 4


def test_the_film_is_ordered_by_the_PLAN_not_by_what_finished_first(tmp_path) -> None:
    """The bug this ordering exists to prevent.

    `step.depends_on` holds the per-segment RELEASE steps, and segments run CONCURRENTLY — so they
    complete out of order. Assembling in completion order would silently shuffle the cut, and a
    shuffled film still plays, which is why nothing downstream would catch it.
    """
    plan = build_film_plan(clips=6, segments=3)
    sim = build_simulation(tmp_path, plan=plan)
    sim.start()
    result = sim.runner.run()

    # First: prove this test is not vacuous. Segment heads generate concurrently, so QC really
    # does finish out of plan order -- 01, 03, 05 land a wave before 02, 04, 06. If assembly ever
    # started following completion order, the film would be shuffled and would still play.
    qc_completion: list[str] = []
    for wave in result.waves:
        for step_key in wave:
            _job, stage, item = step_key.split(":")
            if stage == Stage.QC.value and item not in qc_completion:
                qc_completion.append(item)
    plan_order = [clip.clip_id for clip in plan.clips]
    assert qc_completion != plan_order, "the fixture no longer exercises out-of-order completion"

    # Then: the film follows the PLAN regardless.
    assembled = [cut.source for cut in sim.encoder.assembled[0]]
    expected = [
        sim.repo.get_step(step_id(JOB, Stage.QC, clip.clip_id)).output_ref for clip in plan.clips
    ]
    assert [str(path) for path in assembled] == expected


def test_a_clip_with_no_accepted_take_fails_the_step_rather_than_shipping_short(
    tmp_path,
) -> None:
    """A film quietly missing a clip is the worst possible output, because it looks finished.

    Constructed by clearing one QC step's output_ref, which is the state a rejected-and-exhausted
    clip leaves behind.
    """
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=3, segments=1))
    sim.start()
    sim.runner.run()

    victim = sim.repo.get_step(step_id(JOB, Stage.QC, sim.plan.clips[1].clip_id))
    sim.repo.save_step(victim.model_copy(update={"output_ref": None}))

    step = sim.repo.get_step(step_id(JOB, Stage.ASSEMBLE, "film"))
    with pytest.raises(RuntimeError, match="no accepted take"):
        handle_assemble(sim.rt, step)


def test_assembly_uses_the_film_assembler_and_never_bare_concat(tmp_path) -> None:
    """`Encoder.concat` is literal by contract — whole clips, no trim — so it cannot satisfy
    AC-M1-08. It is not a simpler API for this job; it is the wrong one. The fake records both
    call kinds separately, so this distinction is assertable."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    sim.runner.run()

    assert sim.encoder.assembled, "assemble_cuts must have been called"
    assert sim.encoder.concats == [], "concat cannot produce a shippable film"


def test_the_music_bed_is_optional(tmp_path) -> None:
    """It has to be: the reference film's song was added externally after a 15-second bumper, and
    `docs/01 §8` warns a product cannot assume the user always has one."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    assert sim.rt.music_bed is None
    sim.start()
    sim.runner.run()
    assert sim.repo.get_step(step_id(JOB, Stage.ASSEMBLE, "film")).status is StepStatus.SUCCEEDED
