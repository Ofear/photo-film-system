"""The composition root: real sections wired into one runnable pipeline.

Nothing here contains logic that belongs to a section. What it does contain is the one thing no
section could own — the translation between two `FilmPlan` types that share a name — plus the
wiring itself, which has to live somewhere and must not live inside any of the twelve packages.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from pfs_contracts.domain.policy import PolicyPack
from pfs_contracts.protocols import (
    AudioAnalyzer,
    Encoder,
    FilmAssembler,
    PolicyEngine,
    Queue,
    Storage,
    VideoModel,
    VisionProvider,
)
from pfs_contracts.version import CONTRACT_VERSION
from pfs_orchestrator.clock import Clock
from pfs_orchestrator.ledger import CreditLedger
from pfs_orchestrator.plan import BoundaryKind, ClipPlan, FilmPlan, SegmentPlan
from pfs_orchestrator.ports import FrameInspector, InMemorySpecStore, QCJudge, SpecStore, Workspace
from pfs_orchestrator.queues import InMemoryTopicQueue
from pfs_orchestrator.repository import OutputCache, StepRepository
from pfs_orchestrator.runtime import Runtime

from .context import PipelineContext
from .ports import (
    MasterRecordingAssembler,
    PayloadStagingModel,
    PipelineQCJudge,
    SystemClock,
    VisionFrameInspector,
)
from .stages import RealStageWork


def translate_plan(
    planned: object,
    *,
    job_id: str,
    tenant_id: str,
    resolution: str = "768P",
    retry_budget: int = 2,
    pre_planned: bool = False,
) -> tuple[FilmPlan, list[str]]:
    """Turn `pfs_planning.FilmPlan` into `pfs_orchestrator.FilmPlan`.

    **The one genuinely new piece of code Wave 3 needed.** Two different types with the same name,
    and the split is correct rather than accidental: the planner decides the route, the devices and
    the durations, and knows nothing about steps; the orchestrator owns the step graph, so it is the
    one that must name clips. `PlannedClip` therefore carries `ordinal` and `segment_ordinal` but
    no id, and this function assigns ids in film order.

    Returns the plan and the ordered clip ids, because the caller needs the same ordering to map a
    clip id back to a `PlannedClip` when compiling its prompt.

    Segment boundaries come from the planner and are NOT recomputed. They are what makes segments
    runnable concurrently, and a second implementation of that decision here would eventually
    disagree with the one that produced the plan.

    `pre_planned` is the caller's assertion that the route was SUPPLIED rather than discovered —
    a set of rendered target frames in a fixed order, with the joins already decided. It cannot
    be inferred from the clips, because a pre-planned film's clips are indistinguishable from a
    discovered film's: both are photo-to-photo keyframe transitions, which is the point. It only
    changes which stages the graph builds; the generation mode still comes off each spec.
    """
    clips = list(getattr(planned, "clips", ()))
    if not clips:
        raise ValueError("cannot orchestrate a plan with no clips")

    by_segment: dict[int, list[tuple[int, object]]] = {}
    order: list[str] = []
    for index, clip in enumerate(clips):
        clip_id = f"clip-{index + 1:02d}"
        order.append(clip_id)
        by_segment.setdefault(int(getattr(clip, "segment_ordinal", 0)), []).append((index, clip))

    segments: list[SegmentPlan] = []
    for position, segment_ordinal in enumerate(sorted(by_segment)):
        members = by_segment[segment_ordinal]
        segments.append(
            SegmentPlan(
                segment_id=f"seg-{segment_ordinal + 1}",
                ordinal=position,
                # The first segment starts the chain; every later one begins at a boundary the
                # planner chose, which is a hard cut by construction.
                boundary_kind=BoundaryKind.CHAIN_START
                if position == 0
                else BoundaryKind.HARD_CUT,
                clips=tuple(
                    ClipPlan(
                        clip_id=order[index],
                        ordinal=index,
                        from_asset_id=clip.spec.from_photo,
                        to_asset_id=clip.spec.to_photo,
                        duration_s=clip.spec.duration_s,
                        resolution=getattr(clip, "resolution_hint", None) or resolution,
                    )
                    for index, clip in members
                ),
            )
        )

    # One route or the other, never both. The two have different STAGES -- a scripted film has
    # no photo to understand and no route to find -- so a mixed plan would need two graph shapes
    # at once. Refused here, where both kinds of clip are visible, rather than half-handled in
    # the graph builder.
    scripted_flags = {bool(c.spec.is_scripted) for c in clips}
    if len(scripted_flags) > 1:
        raise ValueError(
            "this plan mixes scripted and photo-routed clips. A scripted film skips stages "
            "2-7 entirely, so the two cannot share one job graph — plan them as two films"
        )
    scripted = scripted_flags.pop()

    plan = FilmPlan(
        job_id=job_id,
        tenant_id=tenant_id,
        # BOTH ends of every join. `from_photo` alone drops the film's last photo, and
        # `build_job_graph` reads `asset_ids` as "every uploaded photo" to place the INGEST and
        # UNDERSTAND steps -- so the final photo would have an ANCHORS step (that list is built
        # from the clips) and no step to ingest or understand it.
        #
        # For a SCRIPTED film these are the reference images, which are the only real assets it
        # has. A scene id is not an asset and must never appear here: it would get an INGEST step
        # for a file that does not exist.
        asset_ids=tuple(
            dict.fromkeys(
                asset
                for clip in clips
                for asset in (
                    clip.spec.reference_asset_ids
                    if clip.spec.is_scripted
                    else (clip.spec.from_photo, clip.spec.to_photo)
                )
            )
        ),
        scripted=scripted,
        pre_planned=pre_planned,
        segments=tuple(segments),
        retry_budget=retry_budget,
    )
    return plan, order


@dataclass
class Pipeline:
    """Everything a caller needs to run one film and inspect what happened."""

    context: PipelineContext
    stage_work: RealStageWork
    plan: FilmPlan


def build_pipeline(
    *,
    workspace: Path,
    tenant: str = "tenant-1",
    project: str = "project-1",
    uploads: Sequence[tuple[str, bytes]],
    vision: VisionProvider,
    policy: PolicyEngine,
    storage: Storage,
    policy_pack: PolicyPack | None = None,
    track: Path | None = None,
    audio: AudioAnalyzer | None = None,
    target_runtime_s: float = 166.5,
) -> Pipeline:
    """Wire the deterministic half of the pipeline and run it far enough to have a plan.

    Deliberately does NOT build a `Runtime`: the orchestrator needs a `FilmPlan`, and the plan is
    itself a product of stages ①-⑦. So the order is run-then-orchestrate, and pretending otherwise
    would mean constructing a Runtime around a plan that does not exist yet.
    """
    from pfs_ingest import IngestPipeline, KeySpace
    from pfs_planning import FilmPlanner

    context = PipelineContext()
    work = RealStageWork(
        ctx=context,
        workspace=workspace,
        vision=vision,
        ingest=IngestPipeline(storage=storage, keys=KeySpace(tenant=tenant, project=project)),
        planner=FilmPlanner(),
        policy=policy,
        policy_pack=policy_pack or PolicyPack(),
        uploads=tuple(uploads),
        track=track,
        audio=audio,
        target_runtime_s=target_runtime_s,
    )

    # Stages ①-⑦, in dependency order. The orchestrator would normally drive these, but it cannot
    # until a plan exists to build a step graph from -- so this is the bootstrap, and it is the
    # honest shape of the dependency rather than a shortcut.
    asset_keys = [name for name, _ in uploads]
    for key in asset_keys:
        work("ingest", key)
    # Iterate ASSETS, not anchors: a deduped asset must still be walked so its not-selected
    # outcome is recorded rather than silently absent. The stages return a distinguishable ref.
    for asset_id in list(context.assets):
        work("anchors", asset_id)
        work("understand", asset_id)
    work("curate", "film")
    work("story", "film")
    work("beat_grid", "film")
    work("transitions", "film")

    plan, order = translate_plan(context.film_plan, job_id="job-1", tenant_id=tenant)
    context.clip_order = order
    return Pipeline(context=context, stage_work=work, plan=plan)


def build_scripted_pipeline(
    *,
    workspace: Path,
    scenes: Sequence[object],
    references: Sequence[tuple[str, bytes]],
    storage: Storage,
    caps: object | None = None,
    identity_names: Sequence[str] = (),
    film_names: Sequence[str] = (),
    tenant: str = "tenant-1",
    project: str = "project-1",
    has_on_image_text: bool = False,
) -> Pipeline:
    """Wire a film planned from a WRITTEN SCRIPT rather than from photographs.

    `identity_names` and `film_names` name uploads that apply to EVERY scene — who is in the
    film, and what the whole film looks like. Named here rather than repeated on every
    `SceneBrief` because they are one decision about the film, and repeating a decision is how
    two scenes come to disagree about it.

    The photo route runs stages ①-⑦ to discover a film: ingest, understand, curate, order,
    beat-grid, then choose a transition for every join. A scripted film skips all of it, because
    none of those questions applies. The author already decided the order, the lengths and what
    each scene contains, so there is no route to find and no device to pick. What remains of ①
    is real and still has to run: the reference images must be ingested, normalized and anchored
    or `ensure_anchor` writes an eleven-byte placeholder and the model is sent that.

    **Naming convention, and it is the reason this function exists rather than being inlined.**
    A `SceneBrief.reference_asset_ids` handed to THIS function names uploads by **file name**,
    as given in `references`. Asset ids do not exist until ingest has run, so an author cannot
    know them. They are rewritten to real asset ids here, which is the same job `translate_plan`
    does for clip ids: binding a human's names to the system's identifiers is a composition
    root's work, not a planner's.

    A name with no matching upload is an error, never a skip. A scene silently losing its look
    reference produces a plausible film that ignores half its art direction.
    """
    from pfs_contracts.domain.capabilities import MINIMAX_H3
    from pfs_ingest import IngestPipeline, KeySpace
    from pfs_planning import plan_scripted_film

    if not references:
        raise ValueError(
            "a scripted film still needs its reference images uploaded; pass them as "
            "(filename, bytes) pairs even when only some scenes use them"
        )
    context = PipelineContext()
    ingest = IngestPipeline(storage=storage, keys=KeySpace(tenant=tenant, project=project))
    report = ingest.ingest_uploads(tuple(references))
    for asset in report.assets:
        context.assets[asset.asset_id] = asset
    for anchor in report.anchors:
        context.anchors[anchor.asset_id] = Path(anchor.key)
    if not context.assets:
        raise RuntimeError(f"ingest accepted none of the {len(references)} reference images")

    by_name = {a.filename: a.asset_id for a in report.assets}
    bound = []
    for scene in scenes:
        names = tuple(getattr(scene, "reference_asset_ids", ()))
        missing = [n for n in names if n not in by_name]
        if missing:
            raise ValueError(
                f"scene {getattr(scene, 'scene_id', '?')!r} references {missing}, which were "
                f"not uploaded. Available: {sorted(by_name)}"
            )
        ids = tuple(by_name[n] for n in names)
        bound.append(scene.model_copy(update={"reference_asset_ids": ids}))

    for label, names in (("identity_names", identity_names), ("film_names", film_names)):
        missing = [n for n in names if n not in by_name]
        if missing:
            raise ValueError(f"{label} references {missing}, which were not uploaded")
    plan = plan_scripted_film(
        tuple(bound),
        caps=caps or MINIMAX_H3,
        identity_asset_ids=tuple(by_name[n] for n in identity_names),
        film_asset_ids=tuple(by_name[n] for n in film_names),
        has_on_image_text=has_on_image_text,
    )
    context.film_plan = plan

    work = RealStageWork(
        ctx=context,
        workspace=workspace,
        # Stages ②-⑦ never run for a scripted film, and these are what they would have used.
        # Passed as the fakes' shape would be a lie: nothing calls them, and a real provider
        # here would suggest something analyses these images. Nothing does -- they are look
        # references, not photographs of a subject.
        vision=_UNUSED_VISION,
        ingest=ingest,
        planner=_UNUSED_PLANNER,
        policy=_UNUSED_POLICY,
        uploads=tuple(references),
    )
    orchestrated, order = translate_plan(plan, job_id="job-1", tenant_id=tenant)
    context.clip_order = order
    return Pipeline(context=context, stage_work=work, plan=orchestrated)


class _Unused:
    """A port a scripted film genuinely never calls. Raises rather than returning something
    plausible: `RealStageWork` requires these fields, and a silent fake would make an accidental
    call look like a working analysis."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str) -> object:
        raise RuntimeError(
            f"a scripted film does not use {self._name}.{attr}: stages 2-7 discover a film from "
            "photographs, and a scripted film was already decided by its author"
        )


_UNUSED_VISION = _Unused("vision")
_UNUSED_PLANNER = _Unused("planner")
_UNUSED_POLICY = _Unused("policy")


def rebind_job(
    pipeline: Pipeline, *, job_id: str, tenant_id: str | None = None
) -> Pipeline:
    """The same planned film, re-translated under the job id the API minted.

    `build_pipeline` has to name a job before one exists — it plans, and a plan needs somewhere to
    go — so it uses a placeholder. The real id arrives with the launch, and it is not cosmetic:
    every step id is `job:stage:item_key`, so a runtime carrying the wrong job id builds a graph
    the API can never address and `GET /jobs/{id}` reports a job with no steps.

    Re-translates rather than patching the id onto the existing plan, so the clip order and the
    segment boundaries come from the one function that assigns them. `context.clip_order` is
    updated in place, because the context is shared with the returned pipeline and two orders for
    one film is the bug `translate_plan` exists to prevent.
    """
    plan, order = translate_plan(
        pipeline.context.require("film_plan"),
        job_id=job_id,
        tenant_id=tenant_id or pipeline.plan.tenant_id,
    )
    pipeline.context.clip_order = order
    return replace(pipeline, plan=plan)


def materialise_anchors(pipeline: Pipeline, storage: Storage, workspace: Workspace) -> list[str]:
    """Copy each route photo's real anchor out of object storage into the run workspace.

    Not a convenience. `handlers._resolve_frames` calls `Workspace.ensure_anchor`, which **writes
    a placeholder** (`b"PNG-ANCHOR:" + asset_id`) when the file is absent — right for a section
    testing itself against fakes, and a silent disaster in a real run: the model would be sent
    eleven bytes of ASCII as the frame the clip has to land on, and nothing would report an error.

    The two sides use different layouts, which is why a translation is needed at all. S2 stores an
    anchor under a `KeySpace` key and reports it on `IngestReport.anchors`; the orchestrator
    addresses it as `{workspace}/anchors/{asset_id}_16x9.png` (`docs/03 §2`). Returns the asset
    ids written, so a caller can assert the count rather than trust it.
    """
    written: list[str] = []
    # A SCRIPTED clip's `from_asset_id`/`to_asset_id` both name the SCENE, which has no photo
    # and therefore no anchor. What it needs materialised is its reference images. Read off the
    # planner's specs rather than the orchestrator's `ClipPlan`, because `ClipPlan` carries only
    # the two ids and a scene id is not one of them.
    planned = getattr(pipeline.context.film_plan, "clips", ())
    wanted: set[str] = set()
    for index, clip in enumerate(pipeline.plan.clips):
        spec = planned[index].spec if index < len(planned) else None
        if spec is not None and spec.is_scripted:
            wanted.update(spec.reference_asset_ids)
        else:
            wanted.update((clip.from_asset_id, clip.to_asset_id))
    for asset_id in sorted(wanted):
        key = pipeline.context.anchors.get(asset_id)
        if key is None:
            # Every clip's photo is a dedupe representative by construction -- the planner only
            # ever sees analysed photos, and only a representative is analysed. Loudly, because
            # if it ever is not, the alternative is a placeholder frame nobody notices.
            raise RuntimeError(
                f"the plan uses photo {asset_id!r}, which has no anchor. Only a dedupe "
                "representative is anchored, so a planned clip pointing at an unanchored photo "
                "means curation and ingest disagree about which photos exist"
            )
        dest = workspace.anchor(asset_id)
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(storage.get(str(key)))
        written.append(asset_id)
    return written


def load_specs(pipeline: Pipeline, specs: SpecStore) -> int:
    """Put the planner's own `TransitionSpec`s into the spec store, keyed by clip id.

    This is the substance of wiring the orchestrator up rather than simulating it.
    `pfs_orchestrator.simulation` fills the same store from `build_transition_spec`, which
    manufactures specs that pass V10/V11 by construction — correct for that section's tests and
    the opposite of what a real film needs, since the whole point of the spec is that a person
    approved it at Gate B.

    Never overwrites a version that already exists: a repair writes a new spec version
    (`created_by="repair:V10"`), and re-loading the planner's proposal over the top would undo the
    repair and re-submit the prompt QC had just rejected. Returns the number written.
    """
    planned = pipeline.context.require("film_plan")
    written = 0
    for clip_id, clip in zip(pipeline.context.clip_order, planned.clips, strict=True):
        if specs.version(clip_id) == 0:
            specs.put(clip_id, clip.spec, created_by="planner")
            written += 1
    return written


def build_runtime(
    pipeline: Pipeline,
    *,
    model: VideoModel,
    repo: StepRepository,
    ledger: CreditLedger,
    queue: Queue | None = None,
    storage: Storage | None = None,
    encoder: Encoder | None = None,
    film_assembler: FilmAssembler | None = None,
    clock: Clock | None = None,
    cache: OutputCache | None = None,
    specs: SpecStore | None = None,
    inspector: FrameInspector | None = None,
    qc: QCJudge | None = None,
    workspace: Path | None = None,
    contact_sheets: Path | None = None,
    music_bed: Path | None = None,
    fps: int = 24,
    resolution: str | None = None,
    anchor_ratio: str | None = None,
) -> Runtime:
    """Build the orchestrator `Runtime` around an already-planned film.

    Three arguments have **no default**, and each absence is the point:

    * `model` — generation is the paid action, and a composition root that quietly defaulted to a
      real provider would spend a user's money on import.
    * `repo` and `ledger` — the two ports that are pure persistence. There is no Postgres in this
      environment, so the only implementations available are `InMemoryStepRepository` and
      `InMemoryCreditLedger`; defaulting to them would look like a wired system and be a single
      process's memory. The ledger matters more than the repository: an empty one has no credits,
      so every film would pause at its first RESERVE, and a *pre-granted* one would be this
      package inventing money. Whoever owns the tenant's balance passes it in.

    Everything else defaults to something real. `queue` is in-memory because the queue is only a
    wake-up hint — the repository is the truth and the scheduler re-derives ready work every tick,
    so a lost message costs a tick, not a film. `clock` is the wall clock. `inspector` asks the
    real vision provider what is in the resolved frame; `qc` is S7's real measurement engine;
    `encoder` and `film_assembler` are one real `FFmpegEncoder`, which satisfies both protocols —
    they stay separate because an implementation must *opt in* to claiming it can assemble a film.

    Two things are done to the pipeline on the way through, and both are wiring rather than
    behaviour: the planner's specs are loaded into the spec store, and the real anchors are
    materialised into the workspace so `ensure_anchor` cannot substitute a placeholder.
    """
    clock = clock or SystemClock()
    work = pipeline.stage_work
    if queue is None:
        # One clock, shared by construction. A queue holding its own `now` drifts, and when it
        # does a step whose `not_before` has passed sits behind a message still being held back.
        queue = InMemoryTopicQueue(clock=clock)
    if storage is None:
        # The same storage the film was ingested into, not a second one: an anchor is addressed
        # by the key `IngestReport.anchors` recorded, and a fresh store holds none of them.
        storage = work.ingest.storage  # type: ignore[assignment]
    if encoder is None:
        from pfs_assembly import FFmpegEncoder

        encoder = FFmpegEncoder()
    if film_assembler is None:
        if not isinstance(encoder, FilmAssembler):
            raise TypeError(
                f"{type(encoder).__name__} satisfies Encoder but not FilmAssembler, so it cannot "
                "assemble a film: `concat` is literal by contract (whole clips, no trim) and "
                "AC-M1-08 grades the frame at each join. Pass `film_assembler=` explicitly"
            )
        film_assembler = encoder
    # Stage 12 renders its ladder off the master, so it needs the same encoder this runtime uses.
    work.encoder = encoder

    # `anchor_ratio` must match the `AnchorFormat.name` ingest wrote under, or the orchestrator
    # addresses a file that does not exist and `ensure_anchor` substitutes a placeholder.
    root = Workspace(
        root=workspace or work.workspace,
        **({"anchor_ratio": anchor_ratio} if anchor_ratio else {}),
    )
    # Stage ⑧ needs both to compile a CHAINED clip: the inspector to read what the previous clip
    # really ended on, and the workspace to find that frame. The SAME two objects this runtime
    # uses, for the reason `encoder` above is shared -- a second inspector would be a second
    # answer to "what is in this frame" for one film, and a second workspace would look in a
    # directory nothing writes to. Set here rather than passed to `build_pipeline` because
    # neither exists until a Runtime is being built.
    frame_inspector = inspector or VisionFrameInspector(vision=work.vision)
    work.inspector = frame_inspector
    work.frames = root
    spec_store = specs if specs is not None else InMemorySpecStore()
    load_specs(pipeline, spec_store)
    materialise_anchors(pipeline, storage, root)

    return Runtime(
        plan=pipeline.plan,
        repo=repo,
        ledger=ledger,
        # `is not None`, not `or`: OutputCache defines __len__, so an empty one is falsy and
        # `cache or OutputCache()` would silently discard the caller's cache -- along with every
        # accepted output in it, which for a paid stage means regenerating what was already paid
        # for.
        cache=cache if cache is not None else OutputCache(),
        clock=clock,
        queue=queue,
        # Wrapped so the ADAPTER receives the payload stage ⑧ actually compiled. Unwrapped,
        # `MiniMaxH3Adapter.submit` falls through to `self.compile(spec, self._default_context())`
        # and generates from a prompt nobody reviewed, at $35-40 a film.
        model=PayloadStagingModel(inner=model, context=pipeline.context),
        storage=storage,
        encoder=encoder,
        # Wrapped so stage 12 can find the film: ASSEMBLE records the master as its step's
        # `output_ref`, and `StageWork.__call__` takes only a stage name and an item key, so
        # DELIVER has no way to be told where it is.
        film_assembler=MasterRecordingAssembler(inner=film_assembler, context=pipeline.context),
        specs=spec_store,
        inspector=frame_inspector,
        qc=qc
        or PipelineQCJudge(
            plan=pipeline.plan,
            specs=spec_store,
            workspace=root,
            context=pipeline.context,
            contact_sheets=contact_sheets,
        ),
        workspace=root,
        stage_work=work,
        # The plan's own choice, not a new one. `translate_plan` carried it from
        # `PlannedClip.resolution_hint`, and S5's router owns the final per-clip call: a clip
        # bearing Hebrew text has to be judged at 2K because 768P garbles it.
        resolution=resolution or pipeline.plan.clips[0].resolution,
        fps=fps,
        music_bed=music_bed,
        # Folded into every generation key, because the same spec compiled by a newer compiler is
        # a different prompt and therefore a different generation. Read off the compiler that
        # actually wrote the prompts rather than passed in, so it cannot be stated wrongly.
        # Names EVERY compiler that could have written a prompt in this film, because the key
        # has to change when any of them does. A scripted film's prompts come from
        # `script_compiler`, and keying only on `compiler` would let a scripted clip cache-hit
        # across a change to the compiler that actually wrote it.
        prompt_compiler_version="+".join(
            type(c).__name__ for c in (work.compiler, work.script_compiler) if c is not None
        )
        + f"@{CONTRACT_VERSION}",
    )


__all__ = [
    "Pipeline",
    "build_pipeline",
    "build_runtime",
    "build_scripted_pipeline",
    "load_specs",
    "materialise_anchors",
    "rebind_job",
    "translate_plan",
]
