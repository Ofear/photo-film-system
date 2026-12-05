"""Everything a handler is allowed to touch, in one injected object.

Assembled once at the edge and passed down. The point is not tidiness — it is that the set of
collaborators a step handler can reach is visible in a single 20-line class, so "the
orchestrator only sequences" is checkable by reading it rather than by trusting it. There is
no planner here, no compiler, no QC metric: only ports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pfs_contracts.protocols import Encoder, FilmAssembler, Queue, Storage, VideoModel

from .clock import Clock
from .ledger import CreditLedger
from .plan import FilmPlan
from .ports import FrameInspector, QCJudge, SpecStore, StageWork, Workspace
from .repository import OutputCache, StepRepository
from .stall import StallPolicy


@dataclass
class Runtime:
    plan: FilmPlan
    repo: StepRepository
    ledger: CreditLedger
    cache: OutputCache
    clock: Clock
    queue: Queue
    model: VideoModel
    storage: Storage
    encoder: Encoder
    #: Separate from `encoder` on purpose. `Encoder.concat` is deliberately literal -- whole
    #: clips, in order, no trim -- so it CANNOT produce a shippable film: `docs/01 §8` may require
    #: a frame trimmed at a join, and AC-M1-08 grades exactly that. `FilmAssembler.assemble_cuts`
    #: takes a frame-accurate cut list. An implementation must opt in to claiming it can assemble.
    film_assembler: FilmAssembler
    specs: SpecStore
    inspector: FrameInspector
    qc: QCJudge
    workspace: Workspace
    stage_work: StageWork
    stall: StallPolicy = field(default_factory=StallPolicy)

    #: Resolution for the generation pass. `docs/06 §5.2` makes 768P the default flow because
    #: attempts cost the *user* 1 credit/second instead of 1.6 — but `docs/01 §6` warns that
    #: 768P garbles Hebrew, so a text-bearing film can only be judged at 2K. The choice is the
    #: caller's; the orchestrator only prices and submits what it is given.
    resolution: str = "768P"

    #: Frame rate of the assembled film. Frames, not seconds, are the unit a cut list speaks in
    #: (`ClipCut`), so this is what converts between them — at 24fps a frame is 41.67ms while
    #: containers store durations to 10ms, and one frame is exactly the error AC-M1-08 is about.
    fps: int = 24

    #: The music bed mixed under the film, or None. Optional because it must be: the reference
    #: film's song was added externally after a 15-second bumper, and `docs/01 §8` warns a product
    #: cannot assume the user always has one -- ambience continuity has to survive without it.
    music_bed: Path | None = None

    #: The prompt compiler's version, folded into every generation key.
    #:
    #: `keys.CONFIG_VERSION` covers THIS section's code changing. It cannot cover S5's, and the
    #: prompt is S5's output: the same `TransitionSpec` compiled by a newer compiler is a
    #: different prompt, which is a different generation. Without this in the key, a compiler
    #: improvement silently serves back takes produced by the prompt it replaced — the cache
    #: would be answering a question nobody asked any more.
    #:
    #: `pfs_contracts.domain.values.ModelPayload.prompt_sha256` is the precise form of this, and
    #: is the right key component once a compiled payload actually reaches the generation worker.
    #: Today it does not: `VideoModel.submit` takes a `ClipSpec`, so the orchestrator never holds
    #: a payload, and inventing a port to carry one through would mean this section knowing about
    #: prompt prose. A version string is the honest amount of coupling for the guarantee needed.
    prompt_compiler_version: str = "unset"

    #: How long a poll step waits before re-enqueueing itself (`docs/03 §3`: `now() + 10s`).
    poll_delay_s: float = 10.0

    #: Backoff before a retryable step becomes ready again (`docs/01 §7`).
    retry_backoff_s: float = 30.0

    #: Reservations must expire so a crashed job cannot permanently sequester a tenant's
    #: credits (`docs/03 §1` rule 3). Two hours comfortably exceeds the ~20-minute wall clock
    #: of a 4-segment film (`docs/01 §6`) plus a full retry ladder.
    reservation_ttl_s: float = 7200.0

    #: A lease long enough to outlive one step, short enough that a dead worker's steps come
    #: back quickly. Generation steps *submit* and return; they never hold a lease for the
    #: three minutes the provider takes.
    lease_ttl_s: float = 300.0

    def now(self) -> float:
        return self.clock.now()


__all__ = ["Runtime"]
