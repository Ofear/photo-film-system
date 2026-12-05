"""PFS section S6: orchestration. See `docs/08 §3`.

Sequences the twelve stages of `docs/01 §1` and does none of their work. What lives here is the
`job_step` state machine, a scheduler tick, dependency resolution, the queue abstraction,
idempotency including the `mutation_token` cache-busting rule, delayed re-enqueue for polling,
resumability, pause-on-402 and per-segment credit reservation.

Three things here carry most of the risk, and each is documented where it is implemented rather
than only here:

* **`graph.build_job_graph`** — the chain edge. Clips serialize *within* a segment because clip
  N+1's `first_frame` is clip N's real extracted last frame; segments run in parallel because a
  segment boundary is a deliberate hard cut that needs no chain frame. Expressed as `depends_on`
  edges, both fall out of one rule and stay resumable.
* **`handlers.run_deferred_validation`** — the two-phase validation split. V1-V9 were settled at
  Gate B; V10/V11 need the *resolved* first frame, so they run in the generation worker
  immediately before `submit()` — still pre-spend — and V10 **auto-repairs** rather than blocking
  a film the user already approved.
* **`keys.step_key`** — the `mutation_token`. Without it a QC-driven retry of an unchanged prompt
  hits the cache and hands the repair ladder back the take QC just rejected, forever.
"""

from .clock import Clock, ManualClock
from .graph import JobGraph, build_job_graph, clip_key, parse_clip_key, step_id
from .handlers import (
    Disposition,
    StepOutcome,
    failure_kind_of,
    handler_for,
    run_deferred_validation,
)
from .keys import artifact_hash, mutation_token, spec_hash, step_key
from .ledger import (
    CreditLedger,
    GenerationRecord,
    InMemoryCreditLedger,
    InsufficientCredits,
    LedgerKind,
    Reservation,
    clip_credits_mc,
    segment_ceiling_mc,
)
from .plan import BoundaryKind, ClipPlan, FilmPlan, SegmentPlan
from .ports import Workspace, qc_pass, qc_reject
from .queues import Topic, topic_for  # noqa: F401  # noqa: F401
from .repository import InMemoryStepRepository, OutputCache, StepRepository
from .runtime import Runtime
from .scheduler import Scheduler, TickReport
from .stall import ESCALATION_ORDER, StallAction, StallPolicy, StallVerdict
from .state import (
    IllegalTransition,
    Job,
    JobStatus,
    JobStep,
    PauseReason,
    Stage,
    StepStatus,
)
from .worker import Runner, RunReport, Worker

__all__ = [
    "ESCALATION_ORDER",
    "BoundaryKind",
    "ClipPlan",
    "Clock",
    "CreditLedger",
    "Disposition",
    "FilmPlan",
    "GenerationRecord",
    "IllegalTransition",
    "InMemoryCreditLedger",
    "InMemoryStepRepository",
    "InsufficientCredits",
    "Job",
    "JobGraph",
    "JobStatus",
    "JobStep",
    "LedgerKind",
    "ManualClock",
    "OutputCache",
    "PauseReason",
    "Reservation",
    "RunReport",
    "Runner",
    "Runtime",
    "Scheduler",
    "SegmentPlan",
    "Stage",
    "StallAction",
    "StallPolicy",
    "StallVerdict",
    "StepOutcome",
    "StepRepository",
    "StepStatus",
    "TickReport",
    "Topic",
    "Worker",
    "Workspace",
    "artifact_hash",
    "build_job_graph",
    "clip_credits_mc",
    "clip_key",
    "failure_kind_of",
    "handler_for",
    "mutation_token",
    "parse_clip_key",
    "qc_pass",
    "qc_reject",
    "run_deferred_validation",
    "segment_ceiling_mc",
    "spec_hash",
    "step_id",
    "step_key",
]
