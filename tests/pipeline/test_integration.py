"""Wave 3: the sections wired to each other instead of to fakes.

Every section had a green suite before this file existed and not one of them had ever been proven
to fit its neighbours. That is what these tests are for, so they assert the *seams* rather than
re-testing behaviour twelve suites already cover.

`VisionProvider` is the contract's fake — no API key, and the vision payload's shape is S3's own
contract test's business. `VideoModel` never appears in THIS file: the deterministic half spends
nothing. `test_runtime.py` runs the generating half against a fake one.

The corpus, the vision fake and the planned `pipeline` fixture live in `conftest.py`.
"""

from __future__ import annotations

import pytest

from pfs_pipeline import translate_plan
from pfs_policy import PolicyPackSpec, TenantPolicyEngine


def test_the_deterministic_pipeline_runs_end_to_end_on_real_sections(pipeline) -> None:
    """The headline: uploads in, a plan out, through six real sections.

    No fake stage work anywhere in this path — ingest normalized and anchored real pixels, the real
    analyzer ran, the real policy engine screened, the real planner routed.
    """
    ctx = pipeline.context
    assert len(ctx.assets) > 0, "ingest produced nothing"
    # NOT 1:1 with assets, and that is correct: `.assets` is every accepted upload while
    # `.anchors` is one per dedupe representative. Measured on this fixture: 12 assets, 8 anchors,
    # the four un-anchored ids being exactly the dedupe duplicates — then 8 allowed, 0 excluded,
    # and a 7-clip plan in 2 segments.
    assert 0 < len(ctx.anchors) <= len(ctx.assets)
    assert len(ctx.analyses) == len(ctx.anchors), "one analysis per representative, no more"
    assert ctx.curation is not None
    assert ctx.film_plan is not None
    assert pipeline.plan.clips, "translation produced no orchestrator clips"


def test_an_analysis_is_identified_by_its_ingest_asset_id(pipeline) -> None:
    """`docs/ccr/pipeline-integration-findings.md` §1, at the seam that found it.

    The analyzer used to derive the id from the image's filename, and the image it is handed is
    an anchor named `{asset_id}_{ratio}.png` — so asset `a_1c50` analysed as `a_1c50_16x9`. The
    id is passed explicitly now, so an analysis is in the ingest id space and the ratio suffix
    appears nowhere in it.
    """
    ctx = pipeline.context
    for asset_id, analysis in ctx.analyses.items():
        assert analysis.asset_id == asset_id, "the analysis renamed the asset"
        assert asset_id in ctx.assets
        assert "16x9" not in analysis.asset_id
    # Not only the row's own id: the placeholder descriptors are stamped with it too.
    for analysis in ctx.analyses.values():
        for person in analysis.people:
            assert "16x9" not in person.descriptor


def test_curation_output_joins_back_to_its_assets(pipeline) -> None:
    """The symptom the CCR was filed for: this join returned an EMPTY LIST — not an error, an
    empty film — because `allowed_ids` had inherited the anchor's filename id space.

    Asserted on the join itself rather than on the id format, because the empty list is what a
    caller sees and the format is only why.
    """
    ctx = pipeline.context
    allowed = ctx.curation.allowed_ids
    assert allowed, "nothing was allowed, so this proves nothing"
    joined = [ctx.assets[i] for i in allowed if i in ctx.assets]
    assert len(joined) == len(allowed)


def test_the_analysis_id_bridge_is_gone(pipeline) -> None:
    """The bridge existed only because the id was wrong. Leaving a dead translation table in
    place is how the next reader concludes two id spaces are legitimate."""
    from pfs_pipeline import PipelineContext

    assert not hasattr(PipelineContext(), "analysis_ids")


def test_anchors_are_the_forced_16x9_2k_format(pipeline) -> None:
    """S2's promise, checked from outside S2: keyframe mode inherits the anchors' ratio, so two
    anchors of differing shape make the model pick one arbitrarily."""
    from pfs_contracts.domain.assets import ANCHOR_16X9

    for anchor in pipeline.context.anchors.values():
        assert str(anchor).endswith(f"_{ANCHOR_16X9.name}.png"), anchor


def test_the_real_policy_engine_satisfies_the_contract_that_analysis_consumes(pipeline) -> None:
    """The seam that needed no adapter, and the reason a frozen protocol was worth the trouble.

    S3 was built against a fake `PolicyEngine` for the whole of Wave 1. S11's `TenantPolicyEngine`
    drops straight in.
    """
    from pfs_contracts.protocols import PolicyEngine

    engine = TenantPolicyEngine(PolicyPackSpec(pack_id="x"), environ={})
    assert isinstance(engine, PolicyEngine)
    assert pipeline.context.curation is not None


def test_an_empty_default_pack_excludes_nothing(pipeline) -> None:
    """The policy reversal, verified end to end rather than in a unit test: a pack that configures
    nothing must drop nothing, so every analysed photo stays available to the planner."""
    curation = pipeline.context.curation
    assert set(curation.excluded_ids) == set(), curation.excluded_ids


def _compilable(pipeline) -> list[str]:
    """The clips that can be compiled *before* anything is generated.

    Only the film's chain start. Every other clip's opening must be written from the previous
    clip's real ending, which does not exist until that clip has been generated — the whole reason
    V10/V11 are DEFERRED. A test that compiled all of them would have to invent a
    `prev_clip_ending`, which is the fabrication `_require_resolved_opening` exists to stop.
    """
    plan = pipeline.context.require("film_plan")
    return [
        clip_id
        for clip_id in pipeline.context.clip_order
        if plan.clips[pipeline.context.clip_index(clip_id)].ordinal == 0
    ]


def test_every_compilable_clip_compiles_to_a_real_prompt(pipeline) -> None:
    """Stage ⑧ against real plans, which is where a compiler meets specs it did not choose.

    S5's own suite fuzzes 288 legal specs. What this adds is that the specs the *planner* actually
    emits are inside that set — a compiler can be correct on every spec it was tested with and
    still meet one the planner produces that it was not.
    """
    ctx = pipeline.context
    compilable = _compilable(pipeline)
    assert compilable, "the plan has no chain start; nothing could be compiled pre-generation"
    for clip_id in compilable:
        ref = pipeline.stage_work("compile", clip_id)
        assert ref == f"prompt/{clip_id}"

    assert len(ctx.payloads) == len(compilable)
    for clip_id, payload in ctx.payloads.items():
        assert payload.prompt.strip(), f"{clip_id} compiled to an empty prompt"
        assert payload.prompt_sha256, "a payload without its hash cannot key the prompt ledger"


def test_a_chained_clip_is_never_compiled_before_its_predecessor_exists(pipeline) -> None:
    """The rule that stops 19b's fabricated plaque, checked at the seam rather than in a unit test.

    This is also where a real bug lived: `_compile` first passed `PlannedClip.ordinal`, which is
    0-based, into `ClipContext.position_in_film`, which S5's suite treats as 1-based. The compiler
    tests `index > 1`, so clip 2 compiled with no resolved opening — a false PASS on exactly this
    rule.

    Asserted on the PAYLOAD rather than on an exception, and that is the stronger form of the same
    guard: the bug it pins produced a prompt, so "no chained clip has a prompt" fails on the bug
    whichever way the pipeline chooses to decline. `_compile` now declines by deferring — the step
    is a dependency of GENERATE and a raise would stop a film that can generate without a
    pre-compiled prompt — and `DEFERRED` in the `output_ref` is what says so out loud
    (`docs/ccr/a-chained-clip-can-never-be-compiled.md`).
    """
    from pfs_pipeline import DEFERRED

    plan = pipeline.context.require("film_plan")
    chained = [
        clip_id
        for clip_id in pipeline.context.clip_order
        if plan.clips[pipeline.context.clip_index(clip_id)].chains_from_previous
    ]
    assert chained, "a single-segment plan of one clip cannot exercise chaining"
    for clip_id in chained:
        assert pipeline.stage_work("compile", clip_id) == f"prompt/{clip_id}{DEFERRED}"
        assert clip_id not in pipeline.context.payloads, (
            f"{clip_id} chains, so its opening can only have been written from the source photo"
        )
        assert clip_id in pipeline.context.deferred_prompts


def test_the_compiler_itself_still_refuses_a_chained_clip(pipeline) -> None:
    """The refusal has not been softened — it has been *anticipated*, one layer out.

    Pinned separately because the deferral above would otherwise be the only thing standing
    between a chained clip and a prompt written from its source photo. This asks S5 directly, with
    the context a caller that ignored the deferral would build.
    """
    from pfs_contracts.domain.spec import ClipContext
    from pfs_models.prose import ProseViolation

    plan = pipeline.context.require("film_plan")
    chained = [c for c in plan.clips if c.chains_from_previous]
    assert chained, "a single-segment plan of one clip cannot exercise chaining"
    clip = chained[0]
    with pytest.raises(ProseViolation, match="prev_clip_ending"):
        pipeline.stage_work.compiler.compile(
            clip.spec,
            ClipContext(
                position_in_film=(clip.ordinal + 1, len(plan.clips)),
                chains_from_previous=True,
                policy=pipeline.stage_work.policy_pack,
            ),
        )


def test_a_segment_start_compiles_without_a_previous_ending(pipeline) -> None:
    """A segment start does not chain — that is what a boundary means, and it is what lets S6 fan
    the segments out in parallel. So it must compile from its source photo with no previous ending.

    Was an `xfail(strict=True)` asserting the correct behaviour rather than pinning the bug, and it
    XPASSed the moment `ClipContext.chains_from_previous` landed — which is the whole reason to
    write it that way round.
    """
    plan = pipeline.context.require("film_plan")
    starts = [
        clip_id
        for clip_id in pipeline.context.clip_order
        if (clip := plan.clips[pipeline.context.clip_index(clip_id)]).ordinal > 0
        and not clip.chains_from_previous
    ]
    assert starts, "this plan has one segment; nothing here to check"
    for clip_id in starts:
        assert pipeline.stage_work("compile", clip_id) == f"prompt/{clip_id}"


def test_no_compiled_prompt_fabricates_speech(pipeline) -> None:
    """The invariant that shipped broken in the reference film, checked on real planner output.

    `clip_11b`'s "a woman turns to answer someone behind her" reached the model and its clip is
    referenced three times in `Dairyco-2026.kdenlive`. The detector now reports rather than refuses,
    so nothing stops such a prompt — which makes this assertion on the *planner's* output the thing
    that actually keeps it out by default.
    """
    from pfs_policy import verify_prompt_text

    for clip_id in _compilable(pipeline):
        pipeline.stage_work("compile", clip_id)
    assert pipeline.context.payloads, "nothing was compiled, so nothing was checked"

    for clip_id, payload in pipeline.context.payloads.items():
        verdict = verify_prompt_text(payload.prompt, subject_id=clip_id)
        speech = [f for f in verdict.flags if "SPEECH" in f.rule_id]
        assert not speech, f"{clip_id}: {[f.evidence for f in speech]}"


def test_the_plan_translation_assigns_ids_in_film_order(pipeline) -> None:
    """The one seam Wave 3 had to build rather than swap.

    Two `FilmPlan` types share a name: the planner's `PlannedClip` has an ordinal and no id,
    because ids belong to whoever owns the step graph. Getting this ordering wrong would produce a
    film that plays but is shuffled.
    """
    plan, order = translate_plan(pipeline.context.film_plan, job_id="j", tenant_id="t")
    assert order == [c.clip_id for c in plan.clips]
    assert [c.ordinal for c in plan.clips] == sorted(c.ordinal for c in plan.clips)
    assert len(set(order)) == len(order), "clip ids must be unique"


def test_segments_survive_the_translation(pipeline) -> None:
    """Segment boundaries are what let segments run concurrently, and they come from the planner.
    Recomputing them here would eventually disagree with the plan that produced them."""
    plan = pipeline.plan
    assert plan.segments
    assert sum(len(s.clips) for s in plan.segments) == len(plan.clips)
    assert [s.ordinal for s in plan.segments] == list(range(len(plan.segments)))


def test_an_unrouted_stage_raises_instead_of_returning_a_plausible_ref(pipeline) -> None:
    """The failure mode this package exists to remove. `FakeStageWork` returns something
    convincing for any stage, so a pipeline missing an implementation looked complete."""
    with pytest.raises(RuntimeError, match="no real implementation"):
        pipeline.stage_work("not_a_stage", "film")


def test_a_stage_whose_input_is_missing_says_so(tmp_path, uploads) -> None:
    """`require` exists because a stage reading None and carrying on is how a film gets assembled
    from nothing — which looks like success."""
    from pfs_pipeline import PipelineContext

    with pytest.raises(RuntimeError, match="which no earlier stage produced"):
        PipelineContext().require("film_plan")
