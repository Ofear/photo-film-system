"""The real `StageWork`: every deterministic stage dispatched to the section that owns it.

This is Wave 3. Until now the orchestrator ran an eleven-stage pipeline against `FakeStageWork`,
which recorded a call and returned a plausible ref — so each section was proven correct in
isolation and never once proven to fit the others.

The dispatch is a table, not an if-chain, for the same reason the orchestrator has no eleven-way
branch: adding a stage should be a table entry. Each entry does three things and no more — read
what it needs from `PipelineContext`, call the owning section, record the product — because logic
that creeps in here is logic that belongs to a section and now lives in two places.

**What integration actually turned up**, since this is the part that could not be known from the
unit suites:

* `pfs_policy.TenantPolicyEngine` satisfies the contract's `PolicyEngine` protocol, so S3 consumes
  the real engine with no adapter at all. That seam was designed right.
* `PhotoAnalysis.to_photo_facts()` bridges S3 to S4's `PlanRequest`, also with no adapter.
* Four of my first-draft assumptions were simply wrong, and each was a signature I had guessed
  rather than read: `TenantPolicyEngine.from_pack` does not exist, `CurationResult` exposes
  `allowed_ids` rather than a `selected` collection, `analyze_track` takes an `AudioAnalyzer`
  first, and `pfs_assembly.deliver` takes a `Timeline` rather than a master path. Integration is
  where guesses die.
* `pfs_planning.FilmPlan` and `pfs_orchestrator.FilmPlan` are **different types with the same
  name**. The planner emits `PlannedClip.spec` with no clip id; the orchestrator's plan assigns
  clip ids because it owns the step graph. `translate_plan` in `compose.py` is that seam, and it
  is the one genuinely new piece of code Wave 3 needed rather than swapped.

**What stays fake, deliberately.** `VideoModel`. Generation is the paid action, and a default that
spends money the moment someone runs the pipeline would be indefensible. Pass a real adapter
explicitly when you mean it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pfs_analysis import CurationConfig, PhotoAnalyzer, curate
from pfs_contracts.domain.capabilities import MINIMAX_H3
from pfs_contracts.domain.policy import PolicyPack
from pfs_contracts.domain.spec import ClipContext
from pfs_contracts.domain.values import BeatGrid
from pfs_contracts.protocols import AudioAnalyzer, Encoder, PolicyEngine, VisionProvider
from pfs_ingest import IngestPipeline
from pfs_models import H3KeyframeCompiler, H3ScriptCompiler, prose
from pfs_orchestrator.ports import FrameInspector, Workspace
from pfs_planning import FilmPlanner, PlanRequest, analyze_track

from .context import PipelineContext

#: One stage's work: given the item key and the dispatcher, produce an `output_ref`.
StageFn = Callable[[str, "RealStageWork"], str]

#: Returned for a clip whose prose cannot be written yet. A CHAINED clip's opening has to be
#: described from the previous clip's real ending (`ClipContext.prev_clip_ending`), which does not
#: exist until that clip has been generated -- and nothing in the system produces the description
#: even once it does. Distinguishable in the step's `output_ref` for exactly that reason: the step
#: succeeded and the prompt is absent, and those two facts have to be readable together.
#: Filed as `docs/ccr/a-chained-clip-can-never-be-compiled.md`.
DEFERRED = "#deferred"

#: Returned for an asset the drop legitimately dropped — a near-duplicate or a rejected upload.
#: A distinguishable ref rather than a raise, because losing one of 148 photos to dedupe is a
#: normal outcome reported at Gate A, not a job failure.
NOT_SELECTED = "#not-selected"

#: Stand-in tempo for a film with no music track. NOT a measurement of anything — see the note in
#: `_story` and `docs/ccr/no-plan-path-for-an-unscored-film.md`. 120 is chosen only because it is
#: obviously round: a plausible-looking 87 or 174 would invite someone to believe it was analysed.
NOMINAL_BPM = 120.0


@dataclass
class RealStageWork:
    """`StageWork` backed by the actual sections."""

    ctx: PipelineContext
    workspace: Path
    vision: VisionProvider
    ingest: IngestPipeline
    planner: FilmPlanner
    policy: PolicyEngine
    #: The contract-side pack, which is what a compiler's `ClipContext` carries. Distinct from the
    #: engine above: S11's `PolicyPackSpec` is its own authoring shape, and conflating the two is
    #: how a tenant's YAML would end up in a prompt.
    policy_pack: PolicyPack = field(default_factory=PolicyPack)
    uploads: tuple[tuple[str, bytes], ...] = ()
    track: Path | None = None
    audio: AudioAnalyzer | None = None
    target_runtime_s: float = 166.5
    curation_config: CurationConfig = field(default_factory=CurationConfig)
    compiler: H3KeyframeCompiler = field(default_factory=H3KeyframeCompiler)
    #: The compiler for SCRIPTED clips -- a written scene plus reference images, with none of
    #: the occluder vocabulary the keyframe compiler needs. `None` means this film has no
    #: scripted clips, and a scripted clip arriving anyway is an error rather than a silent
    #: fall back to `compiler`: the keyframe compiler would write an alignment header promising
    #: a Picture 2 that reference mode does not have. It has no default because
    #: `H3ScriptCompiler` needs an `LLMProvider`, and a default would make a paid call on
    #: import -- the same reason `build_runtime` has no default `model`.
    script_compiler: H3ScriptCompiler | None = None
    #: The encoder stage ⑫ renders its ladder with. `None` builds a real `FFmpegEncoder` on
    #: demand. `build_runtime` passes the SAME object it gives `Runtime.encoder`, because a
    #: second encoder built here would be a second set of profile decisions for one film.
    encoder: Encoder | None = None
    #: Set by `build_runtime`, exactly like `encoder` above, and for the same reason: the runtime
    #: already builds both, and a second inspector or a second workspace here would be a second
    #: answer to "what is in this frame" and "where is the chain frame" for one film. Without
    #: them stage ⑧ can still run -- it just has to defer every chained clip, which is what it
    #: did before there was a producer for `prev_clip_ending` at all.
    inspector: FrameInspector | None = None
    frames: Workspace | None = None
    calls: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, step_stage: str, item_key: str) -> str:
        self.calls.append((step_stage, item_key))
        handler = _DISPATCH.get(step_stage)
        if handler is None:
            # Not a silent pass. An unrouted stage returning a plausible ref is the exact failure
            # this package exists to remove: the pipeline would look complete.
            raise RuntimeError(
                f"stage {step_stage!r} has no real implementation wired in "
                f"(item {item_key!r}) — add it to _DISPATCH or keep using FakeStageWork"
            )
        return handler(item_key, self)


# --------------------------------------------------------------------------- ① ⑥


def _ingest(item_key: str, work: RealStageWork) -> str:
    """Stage ① for one asset.

    The orchestrator schedules INGEST per asset while `IngestPipeline` is survey-shaped — it
    inspects a whole drop before escalating anything, because Gate A is a human review step. So
    the first call does the drop and the rest read it. That is not a workaround: **dedupe is
    inherently cross-asset**, and an asset deciding in isolation whether it duplicates something
    it cannot see is not a decision.
    """
    if not work.ctx.assets:
        report = work.ingest.ingest_uploads(work.uploads)
        for asset in report.assets:
            work.ctx.assets[asset.asset_id] = asset
        for anchor in report.anchors:
            work.ctx.anchors[anchor.asset_id] = Path(anchor.key)
        if not work.ctx.assets:
            raise RuntimeError("ingest accepted no assets; there is no film to make")
    if item_key not in work.ctx.assets:
        return f"ingest/{item_key}{NOT_SELECTED}"
    return f"ingest/{item_key}"


def _anchors(item_key: str, work: RealStageWork) -> str:
    """Stage ⑥. Produced by the same ingest pass that normalized the asset: the crop depends on
    the features, so re-deriving it here would be a second implementation of the trade-off
    `CropPlan` exists to record."""
    work.ctx.require("anchors")
    anchor = work.ctx.anchors.get(item_key)
    return str(anchor) if anchor is not None else f"anchors/{item_key}{NOT_SELECTED}"


# --------------------------------------------------------------------------- ② ③


def _understand(item_key: str, work: RealStageWork) -> str:
    """Stage ②, genuinely per-asset: one VLM call per photo, cacheable per photo."""
    work.ctx.require("assets")
    if item_key not in work.ctx.assets:
        return f"understand/{item_key}{NOT_SELECTED}"
    anchor = work.ctx.anchors.get(item_key)
    if anchor is None:
        # Only a dedupe REPRESENTATIVE has an anchor; `IngestReport.assets` holds every accepted
        # upload, so the two are not 1:1 and analysing an unanchored asset would pay for a VLM
        # call per redundant photo and hand the planner the same photo twice. `ctx.anchors` is
        # built from `IngestReport.anchors`, so this test is exactly membership of
        # `IngestReport.representatives`, which now says so on the type.
        return f"understand/{item_key}{NOT_SELECTED}"
    # The id is CARRIED, not re-derived from the anchor's filename. The anchor is
    # `{asset_id}_{ratio}.png`, so the old stem-derived id was `a_1c50_16x9` for asset `a_1c50`
    # and `curation.allowed_ids` inherited that space -- see `_story`.
    analysis = PhotoAnalyzer(vision=work.vision).analyze(anchor, asset_id=item_key)
    work.ctx.analyses[item_key] = analysis
    return f"analysis/{item_key}"


def _curate(item_key: str, work: RealStageWork) -> str:
    """Stage ③, film-scoped.

    The real `TenantPolicyEngine` goes straight in — it satisfies the contract's `PolicyEngine`,
    so this seam needed no adapter, which is what a frozen protocol is supposed to buy.
    """
    analyses = work.ctx.require("analyses")
    work.ctx.curation = curate(
        tuple(analyses.values()), policy=work.policy, config=work.curation_config
    )
    return f"curation/{item_key}"


# --------------------------------------------------------------------------- ④ ⑤ ⑦


def _story(item_key: str, work: RealStageWork) -> str:
    """Stages ④, ⑤ and ⑦ in one call, because `FilmPlanner.plan` produces them together — and it
    has to: the device library enforces variety across the whole route, so choosing devices
    without the route in hand yields a plan that fails V7 and must be redone."""
    curation = work.ctx.require("curation")
    analyses = work.ctx.require("analyses")
    # `allowed_ids` are ingest asset ids, because `_understand` passed the id to the analyzer
    # instead of letting it be recovered from the anchor's filename. This join is the one that
    # used to return an empty list, and it needs no translation table now.
    selected = [analyses[asset_id] for asset_id in curation.allowed_ids if asset_id in analyses]
    if not selected:
        raise RuntimeError("curation allowed no photos; there is no film to plan")

    # THERE IS NO UNSCORED PATH, and this is a real gap rather than a wiring detail.
    # `PlanRequest.beat_grid` is required and `pfs_planning.beats` rejects `bpm <= 0`, so a film
    # with no music track cannot currently be planned at all -- while `docs/01 §8` warns a product
    # cannot assume the user always has a song, and the reference film's own track was added
    # externally after the bumper. `NOMINAL_BPM` is a placeholder standing in for that missing
    # path, deliberately named so nobody mistakes it for a measurement.
    # Filed as `docs/ccr/no-plan-path-for-an-unscored-film.md`.
    beat_grid = (
        analyze_track(work.audio, work.track)
        if work.track is not None and work.audio is not None
        else BeatGrid(bpm=NOMINAL_BPM)
    )
    # Kept on the context, not discarded. A Gate B edit is this same request with the user's
    # order and join choices substituted, and nothing else about it may change -- see
    # `PipelineContext.plan_request` and `replan.PipelineReplanner`.
    request = PlanRequest(
        photos=tuple(a.to_photo_facts() for a in selected),
        beat_grid=beat_grid,
        caps=MINIMAX_H3,
        target_runtime_s=work.target_runtime_s,
        policy=work.policy_pack,
    )
    work.ctx.plan_request = request
    work.ctx.film_plan = work.planner.plan(request)
    return f"plan/{item_key}"


def _derived_from_story(stage: str) -> StageFn:
    """⑤ and ⑦ are products of ④. These entries record that instead of recomputing them."""

    def run(item_key: str, work: RealStageWork) -> str:
        work.ctx.require("film_plan")
        return f"{stage}/{item_key}"

    return run


# --------------------------------------------------------------------------- ⑧


def _no_resolved_opening(item_key: str, index: int, work: RealStageWork) -> str | None:
    """Why this chained clip's opening cannot be described yet, or None if it can.

    Returned rather than raised. Each of these is a *legitimate* absence, not a defect: a
    `build_pipeline` with no `Runtime` around it has no inspector and no workspace at all, and
    stage ⑧ still has to run for the segment heads.
    """
    if work.inspector is None or work.frames is None:
        return (
            "no FrameInspector and no frame workspace are wired into this StageWork, so the "
            "previous clip's real ending cannot be read (build_runtime sets both)"
        )
    if index == 0 or index > len(work.ctx.clip_order) - 1:
        return f"clip {item_key!r} is marked as chaining but has no predecessor in clip_order"
    frame = work.frames.chain_frame(work.ctx.clip_order[index - 1])
    if not frame.exists():
        # With fix 1 in place this should be unreachable: COMPILE depends on CHAIN_FRAME. Kept
        # because "unreachable" and "checked" are different claims, and the message names the
        # edge so the next person does not go looking for a vision bug.
        return (
            f"the chain frame {frame.name!r} does not exist, so COMPILE ran before "
            "CHAIN_FRAME produced it — the graph edge of docs/03 §3 is missing"
        )
    return None


def _compile(item_key: str, work: RealStageWork) -> str:
    """Stage ⑧: the only place prose is written.

    The payload stays in the context and is never handed to the orchestrator, which submits a
    `ClipSpec`. That asymmetry is deliberate — a payload is prose, and prose is S5's.

    **A chained clip now compiles**, which it could not do before. Two things had to land first,
    both from `docs/ccr/a-chained-clip-can-never-be-compiled.md`:

    * **Fix 1, the graph edge.** `COMPILE(clip N+1)` depends on `CHAIN_FRAME(clip N)`, so by the
      time this runs the previous clip's real last frame is on disk. Before that edge existed
      every prompt in the film was written at gate B, and there was nothing to write from.
    * **Fix 2, a producer for `prev_clip_ending`.** `FrameInspector` yields
      `ResolvedFrameFacts` — objects, people, a source — and `prose.resolved_opening_clause`
      turns those facts into the one clause. The facts come from S3's vision; the WORDS stay in
      S5, because the field goes verbatim into a prompt and prose is S5's alone
      (`docs/08 §7 item 2`). This package must never compose that sentence itself.

    It still **defers rather than raising** when the frame or the inspector is genuinely absent —
    a `build_pipeline` with no `Runtime` around it has neither. The step is a real dependency of
    GENERATE, and the orchestrator does not need the payload to submit: it builds a `ClipSpec`
    from the `TransitionSpec`. A raise would fail the step, escalate it, and stop a film that can
    still generate. What is lost in that case is named on the context: the prompt ledger's row
    and QC's metric 9 for that clip.

    The remaining half of the same CCR is untouched here: nothing calls
    `MiniMaxH3Adapter.stage()`, so a real adapter still compiles from a default context at submit
    time. That is fix 3 and it is a money risk, not a wiring gap.
    """
    plan = work.ctx.require("film_plan")
    index = work.ctx.clip_index(item_key)
    if index is None or index >= len(plan.clips):
        raise RuntimeError(f"no planned clip for {item_key!r}")
    clip = plan.clips[index]
    if clip.spec.is_scripted:
        # A scripted clip is a different dialect, not a variation. It never chains -- reference
        # mode has no anchors -- so there is no resolved opening to read and nothing to defer.
        if work.script_compiler is None:
            raise RuntimeError(
                f"clip {item_key!r} is scripted but no script_compiler is wired into this "
                "StageWork. H3ScriptCompiler needs an LLMProvider, so it has to be passed in "
                "explicitly rather than defaulted"
            )
        work.ctx.payloads[item_key] = work.script_compiler.compile(
            clip.spec,
            ClipContext(
                position_in_film=(clip.ordinal + 1, len(plan.clips)),
                chains_from_previous=False,
                policy=work.policy_pack,
            ),
        )
        return f"prompt/{item_key}"
    prev_clip_ending: str | None = None
    if clip.chains_from_previous:
        reason = _no_resolved_opening(item_key, index, work)
        if reason is not None:
            work.ctx.deferred_prompts[item_key] = reason
            return f"prompt/{item_key}{DEFERRED}"
        assert work.inspector is not None and work.frames is not None  # _no_resolved_opening
        frame = work.frames.chain_frame(work.ctx.clip_order[index - 1])
        # S5 renders it. This package hands over FACTS and never a sentence.
        prev_clip_ending = prose.resolved_opening_clause(work.inspector.inspect(frame))
    work.ctx.payloads[item_key] = work.compiler.compile(
        clip.spec,
        ClipContext(
            # The previous clip's REAL ending, described from the frame that will actually be
            # sent as `first_frame`. Never from the source photo: that is 19b's fabricated
            # plaque, and `_require_resolved_opening` refuses a chained compile without it.
            prev_clip_ending=prev_clip_ending,
            # 1-BASED. `PlannedClip.ordinal` is 0-based and `ClipContext.position_in_film`
            # documents no base at all, so this was wrong in the first draft: passing the raw
            # ordinal let clip 2 -- which chains -- compile with no `prev_clip_ending`, because
            # `_require_resolved_opening` tests `index > 1`. A false PASS on the exact rule that
            # exists to stop 19b's fabricated plaque. S5's own suite fixes the convention at
            # 1-based: `ClipContext(position_in_film=(1, 23))`.
            position_in_film=(clip.ordinal + 1, len(plan.clips)),
            # The planner's own decision, carried rather than re-derived. False for the first clip
            # of every segment.
            chains_from_previous=clip.chains_from_previous,
            policy=work.policy_pack,
        ),
    )
    return f"prompt/{item_key}"


# --------------------------------------------------------------------------- ⑫


def _deliver(item_key: str, work: RealStageWork) -> str:
    """Stage ⑫: the encode ladder off the assembled master.

    Uses `Encoder.ladder` rather than `pfs_assembly.deliver`, which takes a `Timeline`. The
    orchestrator's assemble step renders a frame-accurate cut list and records a master path, so
    the timeline is behind it by then — asking for one back would mean the orchestrator holding
    S8's internal shape.
    """
    master = work.ctx.master
    if master is None:
        raise RuntimeError(
            "nothing to deliver: assembly recorded no master. Stage \u24eb records it through "
            "`Runtime.film_assembler`, so a runtime built without `compose.build_runtime` -- "
            "which wraps the assembler to write it here -- reaches this stage with nothing"
        )
    encoder = work.encoder
    if encoder is None:
        from pfs_assembly import FFmpegEncoder

        encoder = FFmpegEncoder()
    work.ctx.renditions = tuple(encoder.ladder(master))
    return str(master)


_DISPATCH: dict[str, StageFn] = {
    "ingest": _ingest,
    "understand": _understand,
    "curate": _curate,
    "story": _story,
    "beat_grid": _derived_from_story("beats"),
    "anchors": _anchors,
    "transitions": _derived_from_story("transitions"),
    "compile": _compile,
    "deliver": _deliver,
}


__all__ = ["DEFERRED", "NOT_SELECTED", "RealStageWork", "StageFn"]
