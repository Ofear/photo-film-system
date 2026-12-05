"""One handler per stage. Where the orchestration rules actually bite.

A handler is `(Runtime, JobStep) -> StepOutcome`. It may mutate the leased step and it may
persist it, but it never decides what happens next — the worker applies the outcome through
the state machine. That split is what keeps every transition legal by construction instead of
by review.

The eleven deterministic stages share one handler that delegates to the `StageWork` port. The
interesting ones are the five that make up ⑨:

* **GENERATE** — deferred validation (V10/V11) immediately before `submit()`, the
  `mutation_token` key, the accepted-output cache, and pause-on-402.
* **POLL** — delayed re-enqueue, stall detection, the cancel-or-absorb escalation, and the
  point where a confirmed vendor charge becomes a `consume` row.
* **FETCH** — re-fetches, never regenerates.
* **QC** — verdict to repair-or-escalate, bounded by the retry budget the user approved.
* **CHAIN_FRAME** — extracts the real last frame that becomes the next clip's `first_frame`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from pfs_contracts.domain.enums import FailureKind, GenMode, QCVerdict, TaskStatus
from pfs_contracts.domain.errors import (
    NON_RETRYABLE,
    REFETCH_NOT_REGENERATE,
    ProviderError,
)
from pfs_contracts.domain.spec import ClipSpec, TransitionSpec
from pfs_contracts.domain.values import ClipCut, TaskRef
from pfs_contracts.validation.rules import (
    auto_repair_v10,
    blocking,
    may_spend,
    validate_deferred,
)

from .graph import DEFAULT_MAX_ATTEMPTS, clip_key, parse_clip_key, step_id
from .keys import artifact_hash, mutation_token, spec_hash, step_key
from .ledger import (
    GenerationRecord,
    InsufficientCredits,
    clip_credits_mc,
    segment_ceiling_mc,
)
from .plan import ClipPlan
from .runtime import Runtime
from .stall import StallAction
from .state import JobStep, PauseReason, Stage

#: `docs/01 §7`: "3 attempts then escalate". Counts provider-side resubmissions, which the
#: vendor does not charge for — separate from the user's retry budget.
MAX_RESUBMISSIONS = 3


class Disposition(StrEnum):
    SUCCEEDED = "succeeded"
    #: Re-enqueue this same step after a delay. A poll, not a retry: no attempt is consumed.
    DEFER = "defer"
    RETRY = "retry"
    #: The clip needs a whole new generation cycle (QC repair). Handled by extending the graph
    #: with a new attempt rather than resurrecting a succeeded step.
    RETRY_CLIP = "retry_clip"
    FAIL = "fail"
    ESCALATE = "escalate"
    PAUSE_JOB = "pause_job"


@dataclass(frozen=True)
class StepOutcome:
    disposition: Disposition
    output_ref: str | None = None
    delay_s: float = 0.0
    error: dict[str, Any] | None = None
    note: str = ""
    pause_reason: PauseReason | None = None
    #: For RETRY_CLIP: the rule ids the repair ladder wants addressed on the next attempt.
    repairs: tuple[str, ...] = ()


Handler = Callable[[Runtime, JobStep], StepOutcome]


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #


def failure_kind_of(exc: BaseException) -> FailureKind:
    """The `FailureKind` a raised exception represents.

    For anything a provider raises this is a one-line read of `ProviderError.kind` — the whole
    point of `pfs_contracts.domain.errors` is that consumers branch on **data**, so a provider
    growing a new failure mode does not make every `except` clause here wrong.

    The fallback exists for exceptions that are not provider failures at all: a `ClipSpec`
    validator or `Capabilities.validate_request` rejecting a request raises `ValueError`, and a
    handler bug raises whatever it raises. Both have to become a step outcome rather than kill
    the worker, and the two branches differ: a malformed request is OUR bug and will fail
    identically forever (`NON_RETRYABLE`), while an unknown exception is treated as transient
    and gets the step's normal retry budget.
    """
    if isinstance(exc, ProviderError):
        return exc.kind
    if isinstance(exc, ValueError):
        return FailureKind.INVALID_PAYLOAD
    return FailureKind.API_ERROR


def _content_id(path: Path | None) -> str:
    """Identity of an input artifact, by content.

    Content rather than path, because the path of a chain frame is stable across regenerations
    of its source clip while the pixels are not — `chain/{clip_id}_last.png` (`docs/03 §2`).
    Keying on the path would let a regenerated predecessor serve a cache hit built from the
    frame it replaced. Production reads `asset.sha256` instead of re-hashing.
    """
    if path is None:
        # A scripted clip has no anchor to identify. Returned as a fixed marker rather than
        # omitted, so the key keeps its arity and a scripted clip can never collide with a
        # keyframe one that happens to hash the same spec.
        return "no-anchor"
    if not path.exists():
        raise FileNotFoundError(path)
    return artifact_hash(hashlib.sha256(path.read_bytes()).hexdigest())


def _resolve_frames(rt: Runtime, clip: ClipPlan) -> tuple[Path | None, Path | None]:
    """The resolved anchors for one clip. THE chaining decision, in five lines.

    A segment head's `first_frame` is the anchor image — the only clip in a segment whose first
    frame exists before generation starts. Every other clip's is the previous clip's *real
    extracted last frame*, never the pristine photo: measured, the model honours `first_frame`
    to ~3.5 but only lands on `last_frame` to ~12.3, so feeding the photo turns a 2.6-3.7 join
    into a 12-point one (`docs/01 §2`, `CLAUDE.md` rule 6).

    **A SCRIPTED clip has no anchors, and both are None.** Reference roles and
    `first_frame`/`last_frame` are mutually exclusive on H3, so a clip generated from a written
    scene cannot carry either — `ClipSpec._modes_are_exclusive` refuses the mix, and the vendor
    refuses it too. Nothing here is missing; there is simply no frame to resolve.
    `docs/ccr/reference-mode-and-anchors-cannot-both-exist.md`.
    """
    if rt.specs.current(clip.clip_id).is_scripted:
        return None, None
    predecessor = rt.plan.predecessor_of(clip.clip_id)
    if predecessor is None:
        first = rt.workspace.ensure_anchor(clip.from_asset_id)
    else:
        first = rt.workspace.chain_frame(predecessor.clip_id)
        if not first.exists():
            raise RuntimeError(
                f"clip {clip.clip_id} has no chain frame from {predecessor.clip_id}: the "
                "generation step was reached before its chain dependency produced one, which "
                "means the graph edge is missing (docs/03 §3)"
            )
    return first, rt.workspace.ensure_anchor(clip.to_asset_id)


def _previous_take(rt: Runtime, step: JobStep) -> Path:
    """The predecessor's ACCEPTED video, for a scripted clip that continues it.

    Found through this step's own DEPENDENCY EDGE rather than by rebuilding the predecessor's
    step id, and that is the whole point. `Scheduler.extend_for_retry` rewires anything waiting
    on `QC(clip#N)` onto `QC(clip#N+1)` when a take is rejected, so the edge always names the
    attempt that was actually accepted. Recomputing `step_id(..., QC, predecessor.clip_id)`
    would name attempt 1 forever and chain the rest of the film from a take QC threw away —
    silently, because that file is still on disk. `handle_chain_frame` reads its dependency for
    the same reason.

    The graph guarantees the step has succeeded before GENERATE runs (`build_job_graph`'s
    `video_dep`), so anything missing here is a broken graph rather than a race, and saying so
    is more useful than falling back to something plausible.
    """
    qc_steps = [
        dep for dep in step.depends_on if f":{Stage.QC.value}:" in dep
    ]
    if len(qc_steps) != 1:
        raise RuntimeError(
            f"step {step.id} continues a previous scene but depends on {len(qc_steps)} QC "
            f"steps, not exactly one: {qc_steps}. The chain edge in `build_job_graph` is wrong"
        )
    qc = rt.repo.get_step(qc_steps[0])
    if qc.output_ref is None:
        raise RuntimeError(
            f"step {step.id} chains from {qc.item_key}, whose QC step recorded no accepted "
            "take. A chain must never be built on a take QC rejected"
        )
    video = Path(qc.output_ref)
    if not video.exists():
        raise RuntimeError(f"accepted take for {qc.item_key} is gone: {video}")
    return video


def _build_clip_spec(
    rt: Runtime,
    clip: ClipPlan,
    spec: TransitionSpec,
    first: Path | None,
    last: Path | None,
    attempt: int,
    step: JobStep,
) -> ClipSpec:
    """`TransitionSpec` (intent) -> `ClipSpec` (resolved request).

    Built here rather than by the planner because only the generation worker knows whether the
    chain frame exists yet — stated as such in `pfs_contracts.domain.spec`.

    **The mode is read off the spec, not assumed.** A scripted clip goes out in REFERENCE mode
    carrying its look references and no anchors; everything else goes out in KEYFRAME mode as
    before. The two cannot be mixed — `ClipSpec._modes_are_exclusive` refuses it, and so does
    the vendor.
    """
    caps = rt.model.caps
    if spec.is_scripted:
        images = [rt.workspace.ensure_anchor(a) for a in spec.reference_asset_ids]
        if len(images) > caps.ref_image_max:
            # Checked again HERE and not only at planning time, because a repair or a re-plan
            # can change the spec after the plan was made, and the next thing after this is a
            # paid call.
            raise ValueError(
                f"clip {clip.clip_id} carries {len(images)} reference images but "
                f"{rt.model.id} accepts at most {caps.ref_image_max}"
            )
        return ClipSpec(
            clip_id=clip_key(clip.clip_id, attempt),
            transition=spec,
            resolution=rt.resolution,
            duration_s=clip.duration_s,
            mode=GenMode.REFERENCE,
            reference_images=images,
            reference_video=_previous_take(rt, step) if spec.continues_previous else None,
        )
    return ClipSpec(
        clip_id=clip_key(clip.clip_id, attempt),
        transition=spec,
        resolution=rt.resolution,
        duration_s=clip.duration_s,
        mode=GenMode.KEYFRAME,
        first_frame=first,
        # A provider without `last_frame` cannot chain at all: see
        # `Capabilities.supports_chaining`.
        # Sending it anyway would be rejected; omitting it silently is the router's call to
        # degrade loudly, not ours to hide.
        last_frame=last if caps.last_frame else None,
    )


def _reservation_id(rt: Runtime, segment_id: str) -> str | None:
    reserve = rt.repo.get_step(step_id(rt.plan.job_id, Stage.RESERVE, segment_id))
    return reserve.output_ref


def _task_ref(rt: Runtime, step: JobStep) -> TaskRef:
    if step.external_task_id is None or step.external_submitted_at is None:
        raise RuntimeError(f"step {step.id} has no external task to reference")
    return TaskRef(
        provider_id=rt.model.id,
        external_task_id=step.external_task_id,
        submitted_at=step.external_submitted_at,
    )


def record_unbilled_generation(
    rt: Runtime,
    step: JobStep,
    clip: ClipPlan,
    *,
    kind: FailureKind,
    absorbed: bool = False,
    note: str = "",
) -> None:
    """A generation row for an outcome nobody charges the user for (`docs/06 §5.3`).

    Written for every non-billable outcome AND for an absorbed duplicate. Skipping these would
    leave attempt counts and first-attempt pass rate invisible in BI, and under pass-through
    pricing a systematically low quote is how churn happens (AC-M1-09).

    `absorbed` is the *only* way `vendor_charged` becomes true here, and it covers both cases
    where OUR failure may have caused a duplicate charge: the stall race on an uncancellable
    `running` task, and a worker killed inside the submit window with no task reference. Whether
    the vendor charged for a *non*-absorbed failure is not a judgement this function makes —
    `ProviderError.vendor_charged` answers it, and every kind that reaches this path answers no.
    """
    if not absorbed and kind is FailureKind.DOWNLOAD:
        raise ValueError(
            "a download failure is the one non-absorbed kind the vendor DID charge for "
            "(docs/06 §5.2) — the video already exists server-side, so it re-fetches and the "
            "single charge is recorded by the successful poll, not written off here"
        )
    clip_id, attempt = parse_clip_key(step.item_key)
    rt.ledger.record_generation(
        GenerationRecord(
            id=f"gen-{step.item_key}-r{step.resubmissions}-{kind.value}",
            clip_id=clip_id,
            attempt=attempt,
            mutation_token=mutation_token(attempt, step.repairs),
            model_id=rt.model.id,
            resolution=rt.resolution,
            duration_s=clip.duration_s,
            external_task_id=step.external_task_id,
            vendor_charged=absorbed,  # an absorbed duplicate WAS charged — to us, not the user
            credits_mc=0,
            absorbed=absorbed,
            failure_kind=kind,
            note=note,
        )
    )


def _submit(
    rt: Runtime,
    step: JobStep,
    clip: ClipPlan,
    spec: TransitionSpec,
    *,
    attempt: int,
) -> TaskRef | StepOutcome:
    """Submit once. Returns a `TaskRef`, or the outcome that must be applied instead.

    The write ordering is the resumability guarantee. `submit_intent` is persisted BEFORE the
    call and cleared after the `TaskRef` lands, so a worker killed inside that window leaves
    behind a step that says "I may have spent money and have no reference for it" — see
    `scheduler.recover`, which treats that as a stall race and absorbs it rather than either
    billing the user twice or silently abandoning a paid clip.
    """
    first, last = _resolve_frames(rt, clip)
    clip_spec = _build_clip_spec(rt, clip, spec, first, last, attempt, step)

    step.submit_intent = step.input_hash
    rt.repo.save_step(step)

    try:
        ref = rt.model.submit(clip_spec)
    except Exception as exc:
        kind = failure_kind_of(exc)
        record_unbilled_generation(rt, step, clip, kind=kind, note=str(exc))
        step.submit_intent = None
        if kind is FailureKind.BALANCE:
            # Do NOT retry and do NOT burn the rest of the chain. Nothing was charged, so this
            # attempt must also not consume the user's retry budget (`docs/06 §5.2`).
            return StepOutcome(
                Disposition.PAUSE_JOB,
                pause_reason=PauseReason.BALANCE,
                error={"failure_kind": kind.value, "detail": str(exc)},
                note=(
                    "provider reported insufficient balance; pausing the whole job rather "
                    "than stranding the rest of the chain (docs/01 §7)"
                ),
            )
        if kind in NON_RETRYABLE:
            return StepOutcome(
                Disposition.ESCALATE,
                error={"failure_kind": kind.value, "detail": str(exc)},
                note="the provider rejected the payload; an identical retry fails identically",
            )
        return StepOutcome(
            Disposition.RETRY,
            delay_s=rt.retry_backoff_s,
            error={"failure_kind": kind.value, "detail": str(exc)},
        )

    step.external_task_id = ref.external_task_id
    step.external_submitted_at = ref.submitted_at
    step.external_status = TaskStatus.QUEUED
    step.external_updated_at = None
    step.external_unchanged_since = rt.now()
    step.submit_intent = None
    rt.repo.save_step(step)
    return ref


# --------------------------------------------------------------------------- #
# Deterministic stages
# --------------------------------------------------------------------------- #


def handle_stage_work(rt: Runtime, step: JobStep) -> StepOutcome:
    """The eleven stages this section sequences but does not implement."""
    ref = rt.stage_work(step.stage.value, step.item_key)
    return StepOutcome(Disposition.SUCCEEDED, output_ref=ref)


def handle_gate(rt: Runtime, step: JobStep) -> StepOutcome:
    """A gate step only becomes leasable once a human has signalled it.

    Reaching this handler therefore means approval already happened; the step exists to record
    it and to hold the job for however long the wait took. Days is fine (`docs/01 §4`), and
    Gate A is never bypassed (`CLAUDE.md` rule 8).
    """
    return StepOutcome(Disposition.SUCCEEDED, output_ref=f"{step.stage.value}:approved")


# --------------------------------------------------------------------------- #
# ⑨ Credits
# --------------------------------------------------------------------------- #


def handle_reserve(rt: Runtime, step: JobStep) -> StepOutcome:
    """Reserve a segment's credits to the attempt ceiling before its first submit.

    `docs/06 §5.0`: a job that cannot reserve **pauses** instead of failing mid-chain, because
    with chaining a mid-chain stop means the rest of the film cannot be generated at all.
    """
    segment = next(s for s in rt.plan.segments if s.segment_id == step.item_key)

    # Idempotent: a re-run after a crash must adopt the reservation it already made rather
    # than encumber the tenant's credits twice for one segment.
    for existing in rt.ledger.open_reservations(rt.plan.job_id):
        if existing.segment_id == segment.segment_id:
            return StepOutcome(
                Disposition.SUCCEEDED,
                output_ref=existing.id,
                note="adopted the reservation an earlier attempt already made",
            )

    ceiling = segment_ceiling_mc(segment, rt.model.caps, rt.plan.retry_budget)
    try:
        reservation = rt.ledger.reserve(
            tenant_id=rt.plan.tenant_id,
            job_id=rt.plan.job_id,
            segment_id=segment.segment_id,
            credits_mc=ceiling,
            now=rt.now(),
            ttl_s=rt.reservation_ttl_s,
            estimate_basis={
                "clips": len(segment.clips),
                "resolution": rt.resolution,
                "retry_budget": rt.plan.retry_budget,
                "basis": "attempt ceiling, not expected retry factor (docs/06 §5.3)",
            },
        )
    except InsufficientCredits as exc:
        return StepOutcome(
            Disposition.PAUSE_JOB,
            pause_reason=PauseReason.BALANCE,
            error={"failure_kind": FailureKind.BALANCE.value, "shortfall_mc": exc.shortfall_mc},
            note=f"cannot reserve segment {segment.segment_id}: {exc}",
        )
    return StepOutcome(Disposition.SUCCEEDED, output_ref=reservation.id)


def handle_release(rt: Runtime, step: JobStep) -> StepOutcome:
    """Release the unspent remainder once a segment is done (`docs/03 §1` rule 2)."""
    reservation_id = _reservation_id(rt, step.item_key)
    if reservation_id is None:
        return StepOutcome(Disposition.SUCCEEDED, note="no reservation to release")
    released = rt.ledger.release(reservation_id, now=rt.now())
    return StepOutcome(
        Disposition.SUCCEEDED,
        output_ref=reservation_id,
        note=f"released {released} mc of unspent reservation",
    )


# --------------------------------------------------------------------------- #
# ⑨ GENERATE — deferred validation, idempotency, pause-on-402
# --------------------------------------------------------------------------- #


@dataclass
class DeferredGate:
    spec: TransitionSpec
    repairs: list[str] = field(default_factory=list)
    outcome: StepOutcome | None = None
    notes: list[str] = field(default_factory=list)


def run_deferred_validation(
    rt: Runtime, step: JobStep, first_frame: Path | None
) -> DeferredGate:
    """V10/V11, immediately before `submit()` — still pre-spend, so a violation costs nothing.

    This is the half of the two-phase split that Gate B cannot do (`docs/02 §3`,
    `CLAUDE.md`'s "two things most likely to be got wrong"). V1-V9 were settled from the plan
    alone before a credit was spent. V10 and V11 need the **resolved** first frame, which for
    every clip after the first does not exist until the previous clip has been generated — so
    they can only run here, in the generation worker, after chaining has produced it.

    And because they run *after* the user approved the plan, a V10 failure **auto-repairs**
    instead of blocking. That is not leniency: clip 19 asserted a milk carton that was not in
    the resolved frame and lost its pour twice, and the fix that worked was rewriting the prop
    as a frame-edge entry (clip 20's white coat). Blocking a film the user has already paid
    for and approved, over a defect with a known automatic correction, is far worse UX than
    making the correction and recording it.

    V11 is DEGRADING, not BLOCKING — it is recorded and the clip proceeds, because severity is
    ranked, not counted (`pfs_contracts.domain.enums.Severity`).
    """
    clip_id, _ = parse_clip_key(step.item_key)
    gate = DeferredGate(spec=rt.specs.current(clip_id), repairs=list(step.repairs))
    if first_frame is None:
        # A SCRIPTED clip has no resolved first frame, so V10 and V11 have nothing to check
        # against. Skipped and SAID, not silently passed: V11 exists to catch an opening
        # described from the wrong image, and "there was no image" is a different fact from
        # "the image agreed". A reader of the step notes has to be able to tell them apart.
        gate.notes.append(
            "V10/V11 not run: a scripted clip is generated in reference mode and has no "
            "resolved first frame to validate against"
        )
        return gate
    facts = rt.inspector.inspect(first_frame)

    violations = validate_deferred(gate.spec, facts)
    if any(v.rule_id == "V10" for v in blocking(violations)):
        gate.spec = auto_repair_v10(gate.spec)
        rt.specs.put(clip_id, gate.spec, created_by="repair:V10")
        if "V10" not in gate.repairs:
            gate.repairs.append("V10")
        gate.notes.append(
            "V10 auto-repaired pre-spend: props rewritten as FROM_FRAME_EDGE entries"
        )
        violations = validate_deferred(gate.spec, facts)

    if not may_spend(violations):
        standing = blocking(violations)
        gate.outcome = StepOutcome(
            Disposition.ESCALATE,
            error={
                "failure_kind": FailureKind.QC.value,
                "violations": [v.rule_id for v in standing],
                "detail": "; ".join(v.message for v in standing),
            },
            note="deferred validation still blocking after auto-repair; zero credits spent",
        )
        return gate

    gate.notes.extend(f"{v.rule_id} ({v.severity.value}): {v.message}" for v in violations)
    return gate


def handle_generate(rt: Runtime, step: JobStep) -> StepOutcome:
    clip_id, attempt = parse_clip_key(step.item_key)
    clip = rt.plan.clip(clip_id)
    first, last = _resolve_frames(rt, clip)

    gate = run_deferred_validation(rt, step, first)
    step.repairs = tuple(gate.repairs)
    step.notes.extend(gate.notes)
    if gate.outcome is not None:
        return gate.outcome

    # THE cache-busting rule (`docs/01 §5`). The token carries the attempt and every repair
    # applied, so a QC-driven retry of an identical prompt cannot hit the cache and hand the
    # repair ladder back the take QC just rejected.
    token = mutation_token(attempt, step.repairs)
    step.input_hash = step_key(
        Stage.GENERATE,
        input_hashes=(spec_hash(gate.spec), _content_id(first), _content_id(last)),
        params={
            "resolution": rt.resolution,
            "duration_s": clip.duration_s,
            "model": rt.model.id,
            # The prompt is S5's output, not ours, so `CONFIG_VERSION` cannot cover a change to
            # it. See `Runtime.prompt_compiler_version`.
            "compiler": rt.prompt_compiler_version,
        },
        mutation=token,
    )

    cached = rt.cache.get(step.input_hash)
    if cached is not None:
        return StepOutcome(
            Disposition.SUCCEEDED,
            output_ref=cached,
            note="cache hit on an ACCEPTED take for this exact key: correct, and free",
        )

    result = _submit(rt, step, clip, gate.spec, attempt=attempt)
    if isinstance(result, StepOutcome):
        return result
    return StepOutcome(
        Disposition.SUCCEEDED,
        output_ref=result.external_task_id,
        note=f"submitted as {result.external_task_id} (mutation {token})",
    )


# --------------------------------------------------------------------------- #
# ⑨ POLL — delayed re-enqueue, stall escalation, and the billing moment
# --------------------------------------------------------------------------- #


def handle_poll(rt: Runtime, step: JobStep) -> StepOutcome:
    clip_id, attempt = parse_clip_key(step.item_key)
    clip = rt.plan.clip(clip_id)
    generate = rt.repo.get_step(step_id(rt.plan.job_id, Stage.GENERATE, step.item_key))

    if generate.external_task_id is None:
        # GENERATE served an accepted take from the cache: there is no external task, so there
        # is nothing to poll and nothing to charge.
        return StepOutcome(
            Disposition.SUCCEEDED,
            output_ref=generate.output_ref,
            note="no external task (cache hit upstream)",
        )

    if step.external_task_id is None:
        # First poll: adopt the task GENERATE submitted. From here the poll step owns the
        # external lifecycle, including resubmission — a stall is only visible from polling, so
        # the remedy belongs where the symptom is.
        step.external_task_id = generate.external_task_id
        step.external_submitted_at = generate.external_submitted_at
        step.external_unchanged_since = rt.now()
        # The repairs live on the generation step, but every generation row this step writes has
        # to carry the same `mutation_token` that keyed the submit — otherwise BI cannot join a
        # charge back to the prompt version that produced it (`docs/07 §5`).
        step.repairs = generate.repairs

    state = rt.model.poll(_task_ref(rt, step))
    progressed = step.observe_external(state.status, state.updated_at_external, now=rt.now())

    if state.status is TaskStatus.SUCCEEDED:
        return _bill_success(rt, step, clip, attempt, state.output_url)

    if state.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}:
        # The vendor does not charge for a failed generation (`docs/06 §5.2`), so this writes a
        # zero-credit row and resubmits without touching the user's retry budget.
        exhausted = _resubmit_exhausted(step, reason=f"provider task {state.status.value}")
        if exhausted is not None:
            return exhausted
        record_unbilled_generation(
            rt, step, clip, kind=FailureKind.API_ERROR, note=state.error or state.status.value
        )
        return _resubmit(rt, step, clip, attempt, reason=f"provider task {state.status.value}")

    verdict = rt.stall.assess(
        status=state.status,
        stalled_for_s=step.stalled_for(rt.now()),
        progressed=progressed,
        caps=rt.model.caps,
    )
    step.notes.append(f"poll: {verdict.action.value} — {verdict.reason}")

    if verdict.action in {StallAction.HEALTHY, StallAction.WAIT, StallAction.WAIT_LONGER}:
        # Delayed re-enqueue: back to `ready` with `not_before = now + 10s` (`docs/03 §3`).
        # A poll never blocks a worker for the three minutes a generation takes, which is what
        # lets one generation worker hold many in-flight tasks (`docs/01 §3`).
        return StepOutcome(Disposition.DEFER, delay_s=rt.poll_delay_s, note=verdict.reason)

    # The remedy for both remaining verdicts is a resubmission, so the cap is checked BEFORE any
    # row is written. Recording first would leave a generation row — an absorbed one, at our
    # expense — for a resubmission that never happened.
    exhausted = _resubmit_exhausted(step, reason=verdict.reason)
    if exhausted is not None:
        return exhausted

    if verdict.action is StallAction.CANCEL_AND_RESUBMIT:
        result = rt.model.cancel(_task_ref(rt, step))
        step.notes.append(f"cancel: {result.outcome.value} {result.detail}".rstrip())
        record_unbilled_generation(
            rt,
            step,
            clip,
            kind=FailureKind.STALLED,
            note=f"cancelled while queued: {result.outcome.value}",
        )
        return _resubmit(rt, step, clip, attempt, reason=verdict.reason)

    # RESUBMIT_ABSORB: the task is `running` and cannot be cancelled, so racing it may pay
    # twice. We pay. Billing the user for a clip our own stall race generated twice is the one
    # indefensible charge in the system (`docs/06 §5.2`, `CLAUDE.md` rule 7).
    result = rt.model.cancel(_task_ref(rt, step))
    step.notes.append(
        f"cancel refused as expected: {result.outcome.value} {result.detail}".rstrip()
    )
    record_unbilled_generation(
        rt,
        step,
        clip,
        kind=FailureKind.STALLED,
        absorbed=True,
        note="stall race on an uncancellable running task; duplicate absorbed, user not billed",
    )
    step.absorbed = True
    return _resubmit(rt, step, clip, attempt, reason=verdict.reason)


def _bill_success(
    rt: Runtime, step: JobStep, clip: ClipPlan, attempt: int, output_url: str | None
) -> StepOutcome:
    """The vendor confirmed a generation. Charge for it (`docs/06 §5.2`).

    Charged whatever QC later decides: a video was produced, and that is the risk the
    attempt-based meter sells. The `consume` draws down the segment's reservation, so the
    entitlement check that authorised the segment is the same one that funds the clip.
    """
    credits = clip_credits_mc(rt.model.caps, rt.resolution, clip.duration_s)
    generation_id = f"gen-{step.item_key}-r{step.resubmissions}"
    rt.ledger.record_generation(
        GenerationRecord(
            id=generation_id,
            clip_id=clip.clip_id,
            attempt=attempt,
            mutation_token=mutation_token(attempt, step.repairs),
            model_id=rt.model.id,
            resolution=rt.resolution,
            duration_s=clip.duration_s,
            external_task_id=step.external_task_id,
            vendor_charged=True,
            credits_mc=credits,
        )
    )
    reservation_id = _reservation_id(rt, rt.plan.segment_of(clip.clip_id).segment_id)
    if reservation_id is not None:
        rt.ledger.consume(reservation_id, credits, ref_id=generation_id, now=rt.now())
    step.billable_attempts = attempt
    return StepOutcome(
        Disposition.SUCCEEDED,
        output_ref=output_url,
        note=f"vendor charged; consumed {credits} mc against {reservation_id}",
    )


def _resubmit_exhausted(step: JobStep, *, reason: str) -> StepOutcome | None:
    """The resubmission cap, checked before anything is recorded or cancelled."""
    if step.resubmissions < MAX_RESUBMISSIONS:
        return None
    return StepOutcome(
        Disposition.ESCALATE,
        error={"failure_kind": FailureKind.STALLED.value, "detail": reason},
        note=f"{step.resubmissions} resubmissions exhausted; escalating to the user",
    )


def _resubmit(
    rt: Runtime, step: JobStep, clip: ClipPlan, attempt: int, *, reason: str
) -> StepOutcome:
    """Submit a replacement task for the SAME paid attempt.

    Bounded separately from the user's retry budget because none of the triggers — a provider
    failure, a cancelled queue entry, a stall — is a generation the vendor charged for.
    """
    exhausted = _resubmit_exhausted(step, reason=reason)
    if exhausted is not None:
        return exhausted
    step.resubmissions += 1
    spec = rt.specs.current(clip.clip_id)
    result = _submit(rt, step, clip, spec, attempt=attempt)
    if isinstance(result, StepOutcome):
        return result
    step.external_unchanged_since = rt.now()
    return StepOutcome(
        Disposition.DEFER,
        delay_s=rt.poll_delay_s,
        note=f"resubmitted as {result.external_task_id}: {reason}",
    )


# --------------------------------------------------------------------------- #
# ⑨ FETCH — re-fetch, never regenerate
# --------------------------------------------------------------------------- #


def handle_fetch(rt: Runtime, step: JobStep) -> StepOutcome:
    """Download the finished clip.

    `docs/01 §7`: a reference download hung forever at exactly 262144 bytes while the task had
    **already succeeded**. So this is its own step with its own retries, and a hung download
    re-fetches. Regenerating would spend the user's credits a second time for a video that is
    already sitting on the vendor's server.
    """
    clip_id, attempt = parse_clip_key(step.item_key)
    poll = rt.repo.get_step(step_id(rt.plan.job_id, Stage.POLL, step.item_key))

    if poll.external_task_id is None:
        return StepOutcome(
            Disposition.SUCCEEDED,
            output_ref=poll.output_ref,
            note="nothing to fetch (cache hit upstream)",
        )

    dest = rt.workspace.generation(clip_id, attempt)
    try:
        path = rt.model.fetch(_task_ref(rt, poll), dest)
    except Exception as exc:
        kind = failure_kind_of(exc)
        refetch = kind in REFETCH_NOT_REGENERATE
        return StepOutcome(
            # A RETRY of the FETCH step, never of the generation. `REFETCH_NOT_REGENERATE` is the
            # contract saying so, and it is checked rather than assumed: a kind outside that set
            # is a fetch failure whose artifact may genuinely not exist, so the note has to stop
            # claiming otherwise.
            Disposition.RETRY,
            delay_s=rt.retry_backoff_s,
            error={"failure_kind": kind.value, "detail": str(exc)},
            note=(
                "re-fetching; the generation already exists server-side and is not re-run"
                if refetch
                else f"fetch failed ({kind.value}); retrying the download, not the generation"
            ),
        )
    return StepOutcome(Disposition.SUCCEEDED, output_ref=str(path))


# --------------------------------------------------------------------------- #
# ⑩ QC and the chain frame
# --------------------------------------------------------------------------- #


def handle_qc(rt: Runtime, step: JobStep) -> StepOutcome:
    """Ask S7 for a verdict and turn it into repair, escalation or acceptance.

    The retry budget is the user's, approved at Gate B and pre-disclosed (`docs/06 §5.2`
    ①: "attempts must be pre-disclosed and capped, never silently spent"). Hitting the cap
    escalates with the measurement rather than silently continuing — and never silently ships.
    """
    clip_id, attempt = parse_clip_key(step.item_key)
    fetch = rt.repo.get_step(step_id(rt.plan.job_id, Stage.FETCH, step.item_key))
    if fetch.output_ref is None:
        raise RuntimeError(f"QC step {step.id} has no video to judge")
    video = Path(fetch.output_ref)

    report = rt.qc.judge(clip_id, attempt, video)
    step.notes.append(
        f"qc: {report.verdict.value} ({report.worst_severity.value}) "
        f"{'; '.join(report.reasons)}".rstrip()
    )

    if report.verdict is QCVerdict.PASS:
        # The video path, not the verdict: CHAIN_FRAME reads it straight off this dependency,
        # and an accepted take is an asset worth keeping (`docs/01 §5`, measurement W2).
        return StepOutcome(Disposition.SUCCEEDED, output_ref=str(video))

    if report.verdict is QCVerdict.REPAIR and attempt < rt.plan.retry_budget:
        return StepOutcome(
            Disposition.RETRY_CLIP,
            repairs=report.repair_requests,
            note=(
                f"repair ladder: attempt {attempt} rejected "
                f"({', '.join(report.repair_requests)})"
            ),
        )

    return StepOutcome(
        Disposition.ESCALATE,
        error={
            "failure_kind": FailureKind.QC.value,
            "verdict": report.verdict.value,
            "rules": list(report.repair_requests),
            "severity": report.worst_severity.value,
            "shippable": report.is_shippable,
            # Everything `docs/04 §5` says the escalation must carry: the contact sheet and the
            # failed metric in plain language. Passed through verbatim rather than re-derived,
            # because AC-G-01 grades the REASON and a summary this section invented would not be
            # the measurement S7 actually made.
            "reasons": list(report.reasons),
            "contact_sheet": report.contact_sheet,
        },
        note=(
            f"attempt {attempt} of {rt.plan.retry_budget} rejected; escalating to the user "
            "with the measurement and two alternative families (docs/04 §5)"
        ),
    )


def handle_chain_frame(rt: Runtime, step: JobStep) -> StepOutcome:
    """Extract the accepted clip's real last frame — the next clip's `first_frame`.

    Depends on QC acceptance, not on the download, so a chain is never built on a take QC
    rejected (`docs/03 §3`). The edge from here to the next clip's GENERATE is the serial
    constraint, made explicit and therefore resumable.
    """
    accepted = rt.repo.get_step(step.depends_on[0])
    if accepted.output_ref is None:
        raise RuntimeError(f"chain frame for {step.item_key} has no accepted clip to extract from")
    dest = rt.workspace.chain_frame(step.item_key)
    frame = rt.encoder.extract_last_frame(Path(accepted.output_ref), dest)
    return StepOutcome(Disposition.SUCCEEDED, output_ref=str(frame))


def handle_assemble(rt: Runtime, step: JobStep) -> StepOutcome:
    """Render the accepted takes into one film (stage ⑪).

    The step this section was missing entirely. Until now `Stage.ASSEMBLE` fell through to the
    generic `StageWork` port, so an end-to-end run produced every clip and then handed the
    assembly to a fake.

    Three things worth stating because each was a choice:

    * **`film_assembler`, not `encoder`.** `Encoder.concat` is literal by contract — whole clips,
      in order, no trim — and therefore cannot satisfy AC-M1-08 ("no 1-frame stalls"). It is not a
      simpler API for the same job; it is the wrong one.
    * **Clips come from the PLAN, in plan order, not from whatever finished.** `step.depends_on`
      holds the per-segment RELEASE steps, and segments complete out of order because they run
      concurrently. Ordering the film by completion would silently shuffle the cut.
    * **A missing accepted take fails the step rather than being skipped.** A film quietly short
      one clip is the worst possible output: it looks finished. `docs/01 §8`'s trim is a
      *measured* decision, so `src_in` stays 0 here and `pfs_assembly.decide_shared_trim` owns
      that call with the frames in hand — the anchor turned out never to be duplicated on the
      reference corpus, and trimming unconditionally cost 7.5 join points at one join.
    """
    cuts: list[ClipCut] = []
    for clip in rt.plan.clips:
        qc = rt.repo.get_step(step_id(rt.plan.job_id, Stage.QC, clip.clip_id))
        if qc.output_ref is None:
            raise RuntimeError(
                f"cannot assemble: clip {clip.clip_id!r} has no accepted take "
                f"(QC step is {qc.status.value})"
            )
        cuts.append(ClipCut(source=Path(qc.output_ref)))

    if not cuts:
        raise RuntimeError("cannot assemble a film with no accepted clips")

    dest = rt.workspace.film()
    dest.parent.mkdir(parents=True, exist_ok=True)
    master = rt.film_assembler.assemble_cuts(cuts, rt.music_bed, dest, fps=rt.fps)
    return StepOutcome(Disposition.SUCCEEDED, output_ref=str(master))


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #

HANDLERS: dict[Stage, Handler] = {
    Stage.GATE_A: handle_gate,
    Stage.GATE_B: handle_gate,
    Stage.RESERVE: handle_reserve,
    Stage.GENERATE: handle_generate,
    Stage.POLL: handle_poll,
    Stage.FETCH: handle_fetch,
    Stage.QC: handle_qc,
    Stage.CHAIN_FRAME: handle_chain_frame,
    Stage.RELEASE: handle_release,
    Stage.ASSEMBLE: handle_assemble,
}


def handler_for(stage: Stage) -> Handler:
    """Every stage without a bespoke handler delegates to the `StageWork` port. Absence of an
    eleven-way branch here is the boundary of `docs/08 §3` holding."""
    return HANDLERS.get(stage, handle_stage_work)


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "HANDLERS",
    "MAX_RESUBMISSIONS",
    "DeferredGate",
    "Disposition",
    "Handler",
    "StepOutcome",
    "failure_kind_of",
    "handle_assemble",
    "handle_chain_frame",
    "handle_fetch",
    "handle_gate",
    "handle_generate",
    "handle_poll",
    "handle_qc",
    "handle_release",
    "handle_reserve",
    "handle_stage_work",
    "handler_for",
    "record_unbilled_generation",
    "run_deferred_validation",
]
