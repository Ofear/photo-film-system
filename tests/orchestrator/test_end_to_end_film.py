"""The section's done-when: a simulated 23-clip, 4-segment film runs to completion against fakes.

Everything else in this suite tests one rule. This file checks that all of them hold at once on the
reference film's actual shape (`docs/08 §3`, `docs/08 §5`).
"""

from __future__ import annotations

from pfs_orchestrator.ledger import (
    SETTLING_KINDS,
    clip_credits_mc,
    recompute_balances,
    segment_ceiling_mc,
)
from pfs_orchestrator.simulation import (
    REFERENCE_CLIPS,
    REFERENCE_SEGMENTS,
    build_simulation,
)
from pfs_orchestrator.state import JobStatus, Stage, StepStatus

JOB = "job-1"
TENANT = "tenant-1"


def test_the_reference_film_runs_to_completion(sim):
    report = sim.runner.run()

    assert report.stopped_because == "complete"
    assert sim.repo.get_job(JOB).status is JobStatus.COMPLETE
    assert all(s.status is StepStatus.SUCCEEDED for s in sim.repo.steps(JOB))


def test_every_clip_is_generated_exactly_once(sim):
    sim.runner.run()

    submitted = sim.submitted_clip_ids()
    assert len(submitted) == REFERENCE_CLIPS
    assert set(submitted) == {c.clip_id for c in sim.plan.clips}
    # Submit ORDER is not plan order, and that is the point: the four segment heads go out
    # together, so clip-07 is submitted before clip-02.
    assert submitted[:REFERENCE_SEGMENTS] == [s.head.clip_id for s in sim.plan.segments]


def test_exactly_one_generation_row_per_generation(sim):
    """AC-M1-09. Every attempt is recorded, billable or not — here they are all billable."""
    sim.runner.run()

    rows = sim.ledger.generations
    assert len(rows) == REFERENCE_CLIPS
    assert {r.clip_id for r in rows} == {c.clip_id for c in sim.plan.clips}
    assert all(r.vendor_charged and r.credits_mc and not r.absorbed for r in rows)
    assert all(r.mutation_token == "a1" for r in rows), "a clean film needs no mutation"


def test_the_user_pays_for_the_seconds_actually_generated(sim):
    sim.runner.run()

    per_clip = clip_credits_mc(sim.model.caps, sim.rt.resolution, 5)
    assert sim.user_charged_mc() == REFERENCE_CLIPS * per_clip


def test_the_reservation_is_the_ceiling_and_the_remainder_comes_back(sim):
    """Reserve to the attempt ceiling, consume per generation, release the rest
    (`docs/03 §1` rule 2, `docs/06 §5.3`)."""
    granted = sim.ledger.settled_balance_mc(TENANT)
    sim.runner.run()

    ceilings = sum(
        segment_ceiling_mc(s, sim.model.caps, sim.plan.retry_budget) for s in sim.plan.segments
    )
    spent = sim.user_charged_mc()
    assert ceilings == 2 * spent  # retry_budget 2, every clip accepted first time

    assert sim.ledger.open_reservations(JOB) == []
    assert sim.ledger.settled_balance_mc(TENANT) == granted - spent
    assert sim.ledger.available_balance_mc(TENANT) == granted - spent


def test_the_ledger_is_an_append_only_fold(sim):
    sim.runner.run()

    assert recompute_balances(sim.ledger.entries, TENANT) == sim.ledger.settled_balance_mc(TENANT)
    settling = [e for e in sim.ledger.entries if e.kind in SETTLING_KINDS]
    running = 0
    for entry in settling:
        running += entry.delta_mc
        assert entry.balance_after_mc == running


def test_the_step_graph_has_the_shape_the_film_implies(sim):
    sim.runner.run()
    steps = sim.repo.steps(JOB)
    counts = {stage: len([s for s in steps if s.stage is stage]) for stage in Stage}

    for stage in (Stage.COMPILE, Stage.GENERATE, Stage.POLL, Stage.FETCH, Stage.QC):
        assert counts[stage] == REFERENCE_CLIPS, stage
    assert counts[Stage.CHAIN_FRAME] == REFERENCE_CLIPS - REFERENCE_SEGMENTS
    assert counts[Stage.RESERVE] == counts[Stage.RELEASE] == REFERENCE_SEGMENTS
    assert counts[Stage.ASSEMBLE] == counts[Stage.DELIVER] == 1
    assert counts[Stage.GATE_A] == counts[Stage.GATE_B] == 1


def test_assembly_and_delivery_run_only_after_every_segment_is_released(sim):
    report = sim.runner.run()

    assemble_wave = report.wave_of(f"{JOB}:{Stage.ASSEMBLE.value}:film")
    deliver_wave = report.wave_of(f"{JOB}:{Stage.DELIVER.value}:film")
    assert assemble_wave is not None and deliver_wave is not None
    assert assemble_wave < deliver_wave

    for segment in sim.plan.segments:
        release_wave = report.wave_of(f"{JOB}:{Stage.RELEASE.value}:{segment.segment_id}")
        assert release_wave is not None and release_wave < assemble_wave


def test_both_gates_were_passed_before_a_single_credit_was_spent(sim):
    """`CLAUDE.md` rule 8 and `docs/06 §5.0`: Gate A is mandatory, and the first video second is
    the first thing that costs anything."""
    report = sim.runner.run()

    first_spend = min(
        wave
        for clip in sim.plan.clips
        if (wave := report.wave_of(f"{JOB}:{Stage.GENERATE.value}:{clip.clip_id}")) is not None
    )
    for gate in (Stage.GATE_A, Stage.GATE_B):
        gate_wave = report.wave_of(f"{JOB}:{gate.value}:film")
        assert gate_wave is not None and gate_wave < first_spend


def test_the_orchestrator_only_sequenced_and_never_did_a_stages_work(sim):
    """`docs/08 §3`: "must not touch any stage's business logic". Every deterministic stage went
    through the `StageWork` port, and the counts say none was skipped or done twice."""
    sim.runner.run()

    delegated = [stage for stage, _ in sim.stage_work.calls]
    assert delegated.count(Stage.INGEST.value) == len(sim.plan.asset_ids)
    assert delegated.count(Stage.COMPILE.value) == REFERENCE_CLIPS
    # The six stages the orchestrator sequences itself never reach the port. ASSEMBLE joined
    # this set when the real assembly step was written: like CHAIN_FRAME it needs the
    # accepted-take lookup and the plan's order, and like CHAIN_FRAME it does no media work --
    # `handle_assemble` delegates every frame to `FilmAssembler.assemble_cuts`.
    for stage in (
        Stage.GENERATE,
        Stage.POLL,
        Stage.FETCH,
        Stage.QC,
        Stage.CHAIN_FRAME,
        Stage.ASSEMBLE,
    ):
        assert stage.value not in delegated


def test_the_run_is_deterministic(tmp_path, film_plan):
    """Two runs of the same plan produce the same waves. A scheduler whose output depends on dict
    ordering is one that reproduces a customer's bug only sometimes."""
    first = build_simulation(tmp_path / "one", plan=film_plan)
    first.start()
    second = build_simulation(tmp_path / "two", plan=film_plan)
    second.start()

    assert first.runner.run().waves == second.runner.run().waves
