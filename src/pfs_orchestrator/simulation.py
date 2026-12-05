"""A wired-up orchestrator against fakes, plus the reference film's shape.

The section's done-when is a simulated **23-clip, 4-segment film** (`docs/08 §3`), which is the
reference project's actual shape: 23 clips, and four segments because that is what cuts a ~70
minute serial chain to ~18-20 minutes of wall clock (`docs/01 §6`). This module builds that and
nothing else interesting — every collaborator is a fake from `pfs_contracts.fakes` or a fake from
`ports`, so a test asks for a film and gets one.

`build_transition_spec` produces specs that pass V10/V11 by construction: no asserted props, no
opening claims. That is deliberate. Deferred validation is exercised by tests that ask for a
violation explicitly; a default film that tripped V10 on all 23 clips would make every other
test's failure message a mystery.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pfs_contracts.domain.enums import (
    BANNED_DEVICE_FAMILIES,
    ClipRole,
    DeviceFamily,
    EntryMode,
)
from pfs_contracts.domain.spec import TransitionSpec
from pfs_contracts.domain.values import Prop
from pfs_contracts.fakes import (
    Behaviour,
    FakeEncoder,
    FakeStorage,
    FakeVideoModel,
)

from .clock import ManualClock
from .ledger import InMemoryCreditLedger
from .plan import BoundaryKind, ClipPlan, FilmPlan, SegmentPlan
from .ports import (
    FakeFrameInspector,
    FakeQCJudge,
    FakeStageWork,
    InMemorySpecStore,
    Workspace,
)
from .queues import InMemoryTopicQueue
from .repository import InMemoryStepRepository, OutputCache
from .runtime import Runtime
from .scheduler import Scheduler
from .stall import StallPolicy
from .worker import Runner, Worker

#: The reference film (`docs/08 §5`): 23 clips at ~7s of runtime per photo, split into 4 segments.
REFERENCE_CLIPS = 23
REFERENCE_SEGMENTS = 4

#: Families cycled so a test reading a spec sees something plausible. Variety enforcement (V7) is
#: S4's job and is checked at Gate B, not here — but the banned families are excluded, because a
#: simulation that quietly generated 23 clips with `PARTICLE` would be modelling a film Gate B
#: would have rejected.
_FAMILIES = tuple(f for f in DeviceFamily if f not in BANNED_DEVICE_FAMILIES)


def build_transition_spec(
    clip: ClipPlan,
    *,
    props: tuple[Prop, ...] = (),
    opening_claims: tuple[str, ...] = (),
) -> TransitionSpec:
    return TransitionSpec(
        from_photo=clip.from_asset_id,
        to_photo=clip.to_asset_id,
        role=ClipRole.BODY,
        duration_s=clip.duration_s,
        device_family=_FAMILIES[clip.ordinal % len(_FAMILIES)],
        occluder=None,
        props_entering=list(props),
        opening_claims=list(opening_claims),
    )


def build_film_plan(
    *,
    job_id: str = "job-1",
    tenant_id: str = "tenant-1",
    clips: int = REFERENCE_CLIPS,
    segments: int = REFERENCE_SEGMENTS,
    duration_s: int = 5,
    resolution: str = "768P",
    retry_budget: int = 2,
) -> FilmPlan:
    """Split `clips` across `segments` as evenly as possible, longest segments first."""
    if segments > clips:
        raise ValueError("a segment needs at least one clip")
    base, extra = divmod(clips, segments)
    sizes = [base + (1 if i < extra else 0) for i in range(segments)]

    built: list[SegmentPlan] = []
    clip_index = 0
    for ordinal, size in enumerate(sizes):
        members = []
        for position in range(size):
            clip_index += 1
            members.append(
                ClipPlan(
                    clip_id=f"clip-{clip_index:02d}",
                    ordinal=position,
                    from_asset_id=f"asset-{clip_index:02d}",
                    to_asset_id=f"asset-{clip_index + 1:02d}",
                    duration_s=duration_s,
                    resolution=resolution,
                )
            )
        built.append(
            SegmentPlan(
                segment_id=f"seg-{ordinal + 1}",
                ordinal=ordinal,
                boundary_kind=BoundaryKind.CHAIN_START if ordinal == 0 else BoundaryKind.HARD_CUT,
                clips=tuple(members),
            )
        )

    assets = tuple(
        dict.fromkeys(
            a for s in built for c in s.clips for a in (c.from_asset_id, c.to_asset_id)
        )
    )
    return FilmPlan(
        job_id=job_id,
        tenant_id=tenant_id,
        asset_ids=assets,
        segments=tuple(built),
        retry_budget=retry_budget,
    )


#: A prop asserted as already present. V10 rejects it against a resolved frame that does not
#: contain it, which is clip 19's failure verbatim — it asserted a milk carton and lost its pour
#: twice.
MISSING_PROP = Prop(description="cardboard milk carton", entry=EntryMode.NATIVE_TO_SCENE)


@dataclass
class Simulation:
    """Everything wired together, with the handles a test needs to poke at."""

    rt: Runtime
    scheduler: Scheduler
    runner: Runner
    worker: Worker
    clock: ManualClock
    queue: InMemoryTopicQueue
    model: FakeVideoModel
    ledger: InMemoryCreditLedger
    repo: InMemoryStepRepository
    cache: OutputCache
    specs: InMemorySpecStore
    qc: FakeQCJudge
    inspector: FakeFrameInspector
    encoder: FakeEncoder
    storage: FakeStorage
    stage_work: FakeStageWork
    workspace: Workspace

    @property
    def plan(self) -> FilmPlan:
        return self.rt.plan

    def advance(self, seconds: float) -> float:
        return self.clock.advance(seconds)

    def start(self) -> None:
        self.scheduler.start()

    def submitted_clip_ids(self) -> list[str]:
        return [spec.clip_id for spec in self.model.submitted]

    def user_charged_mc(self) -> int:
        return sum(g.credits_mc for g in self.ledger.generations)


def build_simulation(
    tmp_path: Path,
    *,
    plan: FilmPlan | None = None,
    behaviour: Behaviour = Behaviour.SUCCEED,
    polls_until_done: int = 2,
    grant_mc: int = 5_000_000,
    resolution: str = "768P",
    qc: FakeQCJudge | None = None,
    inspector: FakeFrameInspector | None = None,
    stall: StallPolicy | None = None,
    specs: InMemorySpecStore | None = None,
    ledger: InMemoryCreditLedger | None = None,
    repo: InMemoryStepRepository | None = None,
    cache: OutputCache | None = None,
    auto_approve_gates: bool = True,
) -> Simulation:
    film = plan or build_film_plan(resolution=resolution)
    clock = ManualClock()
    # One clock, shared by construction rather than kept in step: a queue holding its own `now`
    # can drift, and when it does a step whose `not_before` has passed sits behind a message the
    # queue is still holding back.
    queue = InMemoryTopicQueue(clock=clock)

    model = FakeVideoModel(behaviour=behaviour, polls_until_done=polls_until_done)
    credit_ledger = ledger or InMemoryCreditLedger()
    credit_ledger.grant(film.tenant_id, grant_mc, now=clock.now(), note="simulation grant")

    spec_store = specs or InMemorySpecStore()
    for clip in film.clips:
        if spec_store.version(clip.clip_id) == 0:
            spec_store.put(clip.clip_id, build_transition_spec(clip), created_by="planner")

    stage_work = FakeStageWork()
    rt = Runtime(
        plan=film,
        repo=repo if repo is not None else InMemoryStepRepository(),
        ledger=credit_ledger,
        # `is not None`, not `or`: OutputCache defines __len__, so an empty one is falsy
        # and `cache or OutputCache()` would silently discard the caller's cache.
        cache=cache if cache is not None else OutputCache(),
        clock=clock,
        queue=queue,
        model=model,
        storage=FakeStorage(),
        # One object serving both ports, which is the honest shape here: the contract's
        # FakeEncoder satisfies `Encoder` AND `FilmAssembler`, and a real FFmpegEncoder does too.
        # They stay separate protocols because an implementation must OPT IN to claiming it can
        # assemble a film rather than inherit a `concat` that quietly does the wrong thing.
        encoder=(_fake_encoder := FakeEncoder()),
        film_assembler=_fake_encoder,
        specs=spec_store,
        inspector=inspector or FakeFrameInspector(),
        qc=qc or FakeQCJudge(),
        workspace=Workspace(root=tmp_path),
        stage_work=stage_work,
        stall=stall or StallPolicy(),
        resolution=resolution,
    )
    scheduler = Scheduler(rt)
    worker = Worker(rt, scheduler)
    runner = Runner(rt, scheduler, worker=worker, auto_approve_gates=auto_approve_gates)
    return Simulation(
        rt=rt,
        scheduler=scheduler,
        runner=runner,
        worker=worker,
        clock=clock,
        queue=queue,
        model=model,
        ledger=credit_ledger,
        repo=rt.repo,  # type: ignore[arg-type]
        cache=rt.cache,
        specs=spec_store,
        qc=rt.qc,  # type: ignore[arg-type]
        inspector=rt.inspector,  # type: ignore[arg-type]
        encoder=rt.encoder,  # type: ignore[arg-type]
        storage=rt.storage,  # type: ignore[arg-type]
        stage_work=stage_work,
        workspace=rt.workspace,
    )


__all__ = [
    "MISSING_PROP",
    "REFERENCE_CLIPS",
    "REFERENCE_SEGMENTS",
    "Simulation",
    "build_film_plan",
    "build_simulation",
    "build_transition_spec",
]
