"""The two-phase validation split — V10/V11 in the generation worker, pre-spend.

`CLAUDE.md`'s first "most likely to be got wrong": V1-V9 are settled at Gate B from the plan
alone, but V10 and V11 need the **resolved** first frame, which for every clip after the first
does not exist until the previous clip has been generated. So they run here, immediately before
`submit()` — still pre-spend, so a violation costs zero credits — and a V10 failure
**auto-repairs** rather than blocking a film the user already approved and paid for.
"""

from __future__ import annotations

from pfs_contracts.domain.enums import EntryMode
from pfs_contracts.domain.spec import TransitionSpec
from pfs_contracts.domain.values import Prop
from pfs_orchestrator.graph import step_id
from pfs_orchestrator.keys import mutation_token
from pfs_orchestrator.ports import FakeFrameInspector, InMemorySpecStore
from pfs_orchestrator.simulation import (
    MISSING_PROP,
    build_film_plan,
    build_simulation,
    build_transition_spec,
)
from pfs_orchestrator.state import Stage, StepStatus

JOB = "job-1"


def one_clip_sim(tmp_path, *, spec: TransitionSpec, objects_visible=(), source="resolved_frame"):
    plan = build_film_plan(clips=1, segments=1)
    specs = InMemorySpecStore()
    specs.put(plan.clips[0].clip_id, spec, created_by="planner")
    return build_simulation(
        tmp_path,
        plan=plan,
        specs=specs,
        inspector=FakeFrameInspector(default_objects=tuple(objects_visible), source=source),
    )


# --------------------------------------------------------------------------- #
# V10 auto-repair
# --------------------------------------------------------------------------- #


def test_a_prop_absent_from_the_resolved_frame_auto_repairs_to_a_frame_edge_entry(tmp_path):
    """Clip 19 asserted a milk carton that was not in the resolved frame and lost its pour
    twice; clip 20's white coat entering from the frame edge is the fix that worked
    (AC-M1-12)."""
    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(plan.clips[0], props=(MISSING_PROP,))
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("stainless tank", "hard hat"))
    sim.start()
    sim.runner.run()

    repaired = sim.specs.current("clip-01")
    assert [p.entry for p in repaired.props_entering] == [EntryMode.FROM_FRAME_EDGE]
    assert sim.repo.get_job(JOB).status.value == "complete"


def test_the_repair_is_recorded_as_a_new_spec_version_leaving_the_original_intact(tmp_path):
    """`transition_spec.created_by = 'repair:<rule>'` (`docs/03 §1`). What the planner actually
    proposed stays recoverable."""
    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(plan.clips[0], props=(MISSING_PROP,))
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("stainless tank",))
    sim.start()
    sim.runner.run()

    history = sim.specs.history("clip-01")
    assert [author for _, author in history] == ["planner", "repair:V10"]
    assert history[0][0].props_entering[0].entry is EntryMode.NATIVE_TO_SCENE


def test_the_repair_is_recorded_on_the_step_and_busts_the_cache_key(tmp_path):
    """A repaired spec must not be able to reuse the key of the version it replaced."""
    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(plan.clips[0], props=(MISSING_PROP,))
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("stainless tank",))
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    assert step.repairs == ("V10",)
    assert mutation_token(1, step.repairs) == "a1+V10"
    assert any("V10 auto-repaired pre-spend" in note for note in step.notes)


def test_the_repair_happens_before_any_spend(tmp_path):
    """AC-M1-11/12: validation is free, and the submitted request carries the repaired spec —
    the model is never asked to generate the version that violated V10."""
    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(plan.clips[0], props=(MISSING_PROP,))
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("stainless tank",))
    sim.start()
    sim.runner.run()

    assert len(sim.model.submitted) == 1
    submitted = sim.model.submitted[0]
    assert submitted.transition.props_entering[0].entry is EntryMode.FROM_FRAME_EDGE


def test_a_prop_that_really_is_in_the_frame_needs_no_repair(tmp_path):
    """V10 must not fire on a prop the resolved frame genuinely contains, or every clip gets a
    spurious mutation and no cache ever hits."""
    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(
        plan.clips[0],
        props=(Prop(description="white visitor coat", entry=EntryMode.NATIVE_TO_SCENE),),
    )
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("white visitor coat", "clipboard"))
    sim.start()
    sim.runner.run()

    assert sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01")).repairs == ()
    assert sim.specs.version("clip-01") == 1


# --------------------------------------------------------------------------- #
# V11 is DEGRADING: recorded, not blocking
# --------------------------------------------------------------------------- #


def test_an_unsupported_opening_claim_is_recorded_and_the_clip_proceeds(tmp_path):
    """19b's phantom wooden plaque. Severity is ranked, not counted — a degrading violation is
    visibly worse but shippable, and blocking a paid film on one would be worse."""
    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(plan.clips[0], opening_claims=("wooden plaque",))
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("stainless tank",))
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    assert step.status is StepStatus.SUCCEEDED
    assert any(note.startswith("V11 (degrading)") for note in step.notes)
    assert sim.repo.get_job(JOB).status.value == "complete"


def test_describing_the_opening_from_the_source_photo_is_still_only_degrading(tmp_path):
    plan = build_film_plan(clips=1, segments=1)
    sim = one_clip_sim(
        tmp_path,
        spec=build_transition_spec(plan.clips[0]),
        objects_visible=("stainless tank",),
        source="source_photo",
    )
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    assert any("V11" in note for note in step.notes)
    assert step.status is StepStatus.SUCCEEDED


# --------------------------------------------------------------------------- #
# When repair cannot help
# --------------------------------------------------------------------------- #


def test_a_v10_violation_that_survives_repair_escalates_without_spending(tmp_path, monkeypatch):
    """Escalate only if repair fails (`docs/02 §3` consequence 3) — and it still costs nothing,
    because this all happens before `submit()`."""
    import pfs_orchestrator.handlers as handlers

    plan = build_film_plan(clips=1, segments=1)
    spec = build_transition_spec(plan.clips[0], props=(MISSING_PROP,))
    sim = one_clip_sim(tmp_path, spec=spec, objects_visible=("stainless tank",))

    # A repair that does not repair: the rule must still refuse to spend.
    monkeypatch.setattr(handlers, "auto_repair_v10", lambda s: s)
    sim.start()
    sim.runner.run()

    step = sim.repo.get_step(step_id(JOB, Stage.GENERATE, "clip-01"))
    assert step.status is StepStatus.ESCALATED
    assert step.error is not None and step.error["violations"] == ["V10"]
    assert sim.model.submitted == [], "a blocking deferred violation must cost zero model spend"
    assert sim.ledger.generations == ()


# --------------------------------------------------------------------------- #
# Why it has to be deferred at all
# --------------------------------------------------------------------------- #


def test_the_resolved_frame_inspected_is_the_chain_frame_for_every_clip_after_the_first(tmp_path):
    """The reason V10/V11 cannot run at Gate B: for clip N+1 the frame they need does not exist
    until clip N has been generated."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=3, segments=1))
    sim.start()
    sim.runner.run()

    inspected = [p.name for p in sim.inspector.inspected]
    assert inspected[0] == "asset-01_16x9.png"  # the segment head: an anchor
    assert "clip-01_last.png" in inspected  # clip 2: the previous clip's real last frame
    assert "clip-02_last.png" in inspected


def test_gate_b_cannot_promise_v10_because_the_frame_does_not_exist_yet(tmp_path):
    """Stated as a scheduling fact: nothing inspects a resolved frame until generation starts."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()

    while sim.repo.get_step(step_id(JOB, Stage.GATE_B, "film")).status is not StepStatus.SUCCEEDED:
        sim.runner.wave()

    assert sim.inspector.inspected == [], (
        "no resolved frame has been inspected by the time Gate B is approved, which is exactly "
        "why its approval cannot promise V10/V11 compliance"
    )
