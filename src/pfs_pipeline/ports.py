"""Real implementations of the four orchestrator ports no section shipped one for.

`pfs_orchestrator.ports` declares `FrameInspector`, `QCJudge` and `StageWork` and ships a *fake*
for each, deliberately — a port whose only implementation is a mock in one test file is not a
boundary. `StageWork` got its real implementation in `stages.py`. The other two get theirs here,
because each needs to know two package names at once and this is the only package allowed to.

Nothing here decides anything. `VisionFrameInspector` asks S3 what is in a frame,
`PipelineQCJudge` asks S7 to measure a clip, and `MasterRecordingAssembler` only writes down
where S8 put the film. Any judgement that appeared in this file would be a second copy of a
decision a section already owns.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pfs_contracts.domain.values import ClipCut, QCReport, ResolvedFrameFacts
from pfs_contracts.protocols import FilmAssembler, VisionProvider
from pfs_orchestrator.graph import parse_clip_key
from pfs_orchestrator.plan import FilmPlan
from pfs_orchestrator.ports import SpecStore, Workspace

from .context import PipelineContext


class SystemClock:
    """Wall-clock time, for a runtime that is actually running.

    `pfs_orchestrator.clock` ships only `ManualClock`, which is right for that section: every
    duration it schedules is 10 to 30 minutes, so a test on a real clock would either sleep for
    half an hour or fake the durations down until they stopped resembling the thing under test.
    Something still has to supply the real one, and choosing it is composition, not orchestration.

    Deliberately has **no `advance`**. `worker.Runner` looks for one with `getattr` and uses it to
    jump the clock to the next deadline; on a real clock that would mean fast-forwarding time
    itself, so its absence is what makes `Runner` stop and wait rather than pretend. A production
    driver polls; only a test advances.
    """

    def now(self) -> float:
        return time.monotonic()


@dataclass
class VisionFrameInspector:
    """`FrameInspector` backed by the real vision provider (S3).

    This is the input V10/V11 cannot run without: what is *actually* visible in the frame that
    will be sent as `first_frame`. For a segment head that is the anchor; for every clip after it
    the previous clip's real extracted last frame, which does not exist until that clip has been
    generated.

    Two details are load-bearing:

    * **Objects come through `to_photo_facts()`, not `PhotoAnalysis.objects` raw.** The planner
      copies an occluder's `source_object` out of `PhotoFacts.objects`, which is speech-trimmed
      and V12-capped on the way out of analysis (`pfs_analysis.schema`). Comparing V10's asserted
      props against the untrimmed list would compare two different string spaces, and a
      near-miss there reads as "the prop is absent" — which auto-repairs a clip that was fine.
    * **`source` is always `"resolved_frame"`.** It looks like a bug and is not: V11 rejects
      `"source_photo"` to catch an opening described from the *original photo* when a generated
      chain frame is what will be fed. Every path that reaches this inspector passes the frame
      that will really be sent, anchor included — a segment head has no earlier clip to have
      drifted from it.
    """

    vision: VisionProvider
    source: str = "resolved_frame"
    inspected: list[Path] = field(default_factory=list)

    def inspect(self, frame: Path) -> ResolvedFrameFacts:
        from pfs_analysis import PhotoAnalyzer

        self.inspected.append(frame)
        analysis = PhotoAnalyzer(vision=self.vision).analyze(frame, asset_id=frame.stem)
        return ResolvedFrameFacts(
            objects_visible=tuple(analysis.to_photo_facts().objects),
            source=self.source,
        )


@dataclass
class PipelineQCJudge:
    """`QCJudge` backed by S7's real measurement engine.

    `evaluate_file` decodes the clip and measures it — pure arithmetic over frames, no model call
    — so the only thing this adapter does is assemble the `QCContext` S7 asks for out of things
    the orchestrator already holds. Each field below is answered from exactly one owner:

    * `transition` from the **spec store**, never from the plan. A repair writes a new spec
      version, and judging attempt 2 against the spec attempt 1 was generated from would grade
      the wrong prose.
    * `prev_last_frame` from `plan.predecessor_of`, so metric 4 (the join) is measured against
      the frame that really preceded this clip and is `None` at a segment head, where nothing did.
    * `payload` from the pipeline context, so metric 9 can scan the finished prose for fabricated
      speech without a model call. Absent for a clip whose prompt this process did not compile —
      honest, and it costs one suppressed metric rather than a defaulted verdict.
    """

    plan: FilmPlan
    specs: SpecStore
    workspace: Workspace
    context: PipelineContext
    #: Where contact sheets go. `docs/04 §5`'s escalation shows the user a sheet, so this is not
    #: decoration — but rendering one costs a decode, so a caller may decline it.
    contact_sheets: Path | None = None
    judged: list[tuple[str, int]] = field(default_factory=list)

    def judge(self, clip_id: str, attempt: int, video: Path) -> QCReport:
        from pfs_qc import QCContext, evaluate_file

        self.judged.append((clip_id, attempt))
        clip = self.plan.clip(clip_id)
        predecessor = self.plan.predecessor_of(clip_id)
        prev_last = (
            self.workspace.chain_frame(predecessor.clip_id) if predecessor is not None else None
        )
        payload = self.context.payloads.get(clip_id)
        sheet = (
            self.contact_sheets / clip_id / f"{attempt}.jpg"
            if self.contact_sheets is not None
            else None
        )
        if sheet is not None:
            sheet.parent.mkdir(parents=True, exist_ok=True)
        context = QCContext(
            clip_id=clip_id,
            transition=self.specs.current(clip_id),
            prev_last_frame=prev_last if prev_last is not None and prev_last.exists() else None,
            from_anchor=_existing(self.workspace.anchor(clip.from_asset_id)),
            to_anchor=_existing(self.workspace.anchor(clip.to_asset_id)),
            # The anchor the clip is meant to LAND on. Same file as `to_anchor` and named
            # separately on purpose: metric 8 grades arrival, metric 5 grades co-presence, and a
            # clip can pass one while failing the other.
            target_anchor=_existing(self.workspace.anchor(clip.to_asset_id)),
            payload=payload,
            repairs_used=max(0, attempt - 1),
        )
        return evaluate_file(video, context, contact_sheet=sheet)


def _existing(path: Path) -> Path | None:
    """A missing anchor is not an error — S7 suppresses the metrics it cannot measure rather
    than failing them, because a suppressed metric is honest and a defaulted one is a lie."""
    return path if path.exists() else None


@dataclass
class MasterRecordingAssembler:
    """A `FilmAssembler` that delegates, then writes the master path onto the context.

    Exists because of a genuine gap in the `StageWork` port rather than for tidiness. Stage ⑪
    records the assembled master as the ASSEMBLE step's `output_ref`, and stage ⑫ is
    `stage_work("deliver", "film")` — a call whose only arguments are a stage name and an item
    key. So DELIVER cannot be told where the film is, and `_deliver` would raise on a film that
    had just been assembled successfully. Filed as
    `docs/ccr/stage-work-cannot-see-its-predecessors-output.md`.

    It carries no assembly logic of its own, which is the point: `assemble_cuts` is S8's, and a
    wrapper that adjusted a cut list on the way through would be this package editing a film.
    """

    inner: FilmAssembler
    context: PipelineContext

    def assemble_cuts(
        self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int
    ) -> Path:
        master = self.inner.assemble_cuts(cuts, audio, dest, fps=fps)
        self.context.master = Path(master)
        return master


@dataclass
class PayloadStagingModel:
    """A `VideoModel` that hands the COMPILED payload to the adapter before submitting.

    This closes the third finding of `docs/ccr/a-chained-clip-can-never-be-compiled.md`, which
    was the money one. `MiniMaxH3Adapter.submit` reads:

        payload = self._staged.get(spec.clip_id) or self.compile(spec, self._default_context())

    Nothing ever called `stage()`. So every real submission fell through to the right-hand
    branch and **re-compiled from a DEFAULT `ClipContext`** — no `prev_clip_ending`, an invented
    `position_in_film`, and for a scripted clip the wrong compiler entirely. Stage ⑧ had already
    written the correct prompt, run it past the three prose gates, and recorded its hash in the
    prompt ledger. The model then generated from a different one, at $35-40 a film, and every
    artifact said otherwise.

    A wrapper rather than a change to either side, and for the same reason
    `MasterRecordingAssembler` is one: `StageWork.__call__` takes a stage name and an item key,
    so the orchestrator has no way to be handed a payload, and `docs/08 §7 item 2` says it must
    not hold one anyway — a payload is prose. This package is the composition root and is the one
    place that legitimately sees both the context and the model.

    **Missing payload is refused, not defaulted.** That is the whole guard. A model that cannot
    stage is passed through untouched, because there is nothing to hand it.
    """

    inner: Any
    context: PipelineContext

    def submit(self, spec: Any) -> Any:
        if hasattr(self.inner, "stage"):
            # `clip-7#2` -> `clip-7`. The ledger keys attempts; the payload is per clip.
            clip_id, _attempt = parse_clip_key(spec.clip_id)
            payload = self.context.payloads.get(clip_id)
            if payload is None:
                raise RuntimeError(
                    f"clip {clip_id!r} has no compiled payload, so submitting would let the "
                    f"adapter compile its own from a default ClipContext — no prev_clip_ending "
                    f"and an invented position_in_film. Refusing: this is the paid call"
                )
            # Keyed by the ATTEMPT key, which is what `submit` looks up.
            self.inner.stage(spec.clip_id, payload)
        return self.inner.submit(spec)

    def __getattr__(self, attr: str) -> Any:
        """Everything else is the adapter's, unchanged. `caps`, `id`, `poll`, `fetch`, `cancel`
        and `cost_estimate` all belong to it, and re-implementing any of them here would be a
        second answer to a question it already answers."""
        return getattr(self.inner, attr)


__all__ = [
    "MasterRecordingAssembler",
    "PayloadStagingModel",
    "PipelineQCJudge",
    "SystemClock",
    "VisionFrameInspector",
]
