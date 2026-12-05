"""Ports for the work the orchestrator sequences but does not do.

`docs/08 §3` on this section: *"Must not touch: any stage's business logic — it only
sequences."* Kept honest by never importing another section. Where a dependency already has a
contract protocol (`VideoModel`, `Storage`, `Encoder`, `Queue`) that protocol is used
directly. Where it does not — QC's verdict, the analysis of a resolved frame, the specs the
planner emitted — the port is declared here and a fake ships alongside it, because a port
whose only implementation is a mock in one test file is not a boundary.

The fakes are deliberately dumb. Any cleverness in them would be this section quietly
reimplementing another's logic, and a fake that is easier than reality is a lie every test
here inherits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from pfs_contracts.domain.enums import QCVerdict, Severity
from pfs_contracts.domain.spec import TransitionSpec
from pfs_contracts.domain.values import QCMetric, QCReport, ResolvedFrameFacts


# --------------------------------------------------------------------------- #
# Specs (S4 emits, S5 repairs, the orchestrator only routes)
# --------------------------------------------------------------------------- #
@runtime_checkable
class SpecStore(Protocol):
    """Versioned `TransitionSpec`s per clip (`transition_spec` table, `docs/03 §1`)."""

    def current(self, clip_id: str) -> TransitionSpec: ...
    def put(self, clip_id: str, spec: TransitionSpec, *, created_by: str) -> int: ...
    def version(self, clip_id: str) -> int: ...


@dataclass
class InMemorySpecStore:
    """Append-only spec versions. A repair writes a NEW version with `created_by` set to
    `repair:<rule>`, matching `transition_spec.created_by` — the original stays on record, so
    what the planner actually proposed is still recoverable after three repairs."""

    _versions: dict[str, list[tuple[TransitionSpec, str]]] = field(default_factory=dict)

    def current(self, clip_id: str) -> TransitionSpec:
        return self._versions[clip_id][-1][0]

    def put(self, clip_id: str, spec: TransitionSpec, *, created_by: str) -> int:
        history = self._versions.setdefault(clip_id, [])
        history.append((spec, created_by))
        return len(history)

    def version(self, clip_id: str) -> int:
        return len(self._versions.get(clip_id, ()))

    def history(self, clip_id: str) -> tuple[tuple[TransitionSpec, str], ...]:
        return tuple(self._versions.get(clip_id, ()))


# --------------------------------------------------------------------------- #
# Resolved-frame analysis — the input V10/V11 cannot run without
# --------------------------------------------------------------------------- #
@runtime_checkable
class FrameInspector(Protocol):
    """What is *actually* visible in the frame that will be sent as `first_frame`.

    This is the port the whole deferred-validation split hangs on. For a segment head the
    frame is the anchor image; for every clip after it, the frame is the previous clip's real
    extracted last frame and therefore does not exist until that clip has been generated.
    """

    def inspect(self, frame: Path) -> ResolvedFrameFacts: ...


@dataclass
class FakeFrameInspector:
    """Returns canned facts per frame path.

    `source` is `"resolved_frame"` for both a chain frame and a segment head's anchor, which
    is correct and worth stating because it looks like a bug: V11 rejects `"source_photo"` to
    catch an opening described from the *original photo* when a generated chain frame is what
    will actually be fed. A segment head's anchor IS the resolved first frame — there is no
    earlier clip to have drifted from it — so describing from it is exactly right.
    """

    objects: dict[str, tuple[str, ...]] = field(default_factory=dict)
    default_objects: tuple[str, ...] = ()
    source: str = "resolved_frame"
    inspected: list[Path] = field(default_factory=list)

    def inspect(self, frame: Path) -> ResolvedFrameFacts:
        self.inspected.append(frame)
        return ResolvedFrameFacts(
            objects_visible=self.objects.get(frame.name, self.default_objects),
            source=self.source,
        )


# --------------------------------------------------------------------------- #
# QC (S7)
# --------------------------------------------------------------------------- #
@runtime_checkable
class QCJudge(Protocol):
    """S7's verdict on one generated clip.

    Returns `pfs_contracts.domain.values.QCReport` rather than a shape of this section's own: three
    sections consume a verdict — the orchestrator decides advance/repair/escalate, S9 prices the
    regenerate dialog, S10 renders the escalation screen — and none of them should be assembling
    it from loose metrics. The report carries what the escalation of `docs/04 §5` needs: the
    contact sheet, the failed metric in plain language via `reasons`, and `repair_requests` keyed
    by rule so the repair ladder knows which rung to try.
    """

    def judge(self, clip_id: str, attempt: int, video: Path) -> QCReport: ...


def qc_pass(clip_id: str) -> QCReport:
    """A clean report. Used as the default for clips a test does not script."""
    return QCReport(clip_id=clip_id, verdict=QCVerdict.PASS)


def qc_reject(
    clip_id: str,
    *,
    verdict: QCVerdict = QCVerdict.REPAIR,
    rules: tuple[str, ...] = (),
    metric: str = "frozen_samples",
    reason: str = "",
    severity: Severity = Severity.DEGRADING,
) -> QCReport:
    """A report that fails one metric, with the REASON attached.

    The reason is not decoration: AC-G-01 grades the reason, not the rejection, and the repair
    ladder is keyed on it. A helper that omitted it would let every test here assert on a verdict
    that happened to be right for the wrong measurement.
    """
    return QCReport(
        clip_id=clip_id,
        verdict=verdict,
        metrics=(
            QCMetric(
                name=metric,
                value=1.0,
                threshold=0.0,
                passed=False,
                severity=severity,
                reason=reason or metric,
            ),
        ),
        repair_requests=rules,
        contact_sheet=f"qc/{clip_id}/contact.jpg",
    )


@dataclass
class FakeQCJudge:
    """Scripted reports: `{clip_id: [report_for_attempt_1, report_for_attempt_2, ...]}`.

    Anything unscripted passes, so a 23-clip film needs no boilerplate and a test that cares
    about the repair ladder scripts only the clip it is about.
    """

    script: dict[str, list[QCReport]] = field(default_factory=dict)
    judged: list[tuple[str, int]] = field(default_factory=list)

    def judge(self, clip_id: str, attempt: int, video: Path) -> QCReport:
        self.judged.append((clip_id, attempt))
        reports = self.script.get(clip_id, [])
        if attempt <= len(reports):
            return reports[attempt - 1]
        return qc_pass(clip_id)


# --------------------------------------------------------------------------- #
# Everything deterministic (S2, S3, S4, S5, S8) — sequenced, never implemented here
# --------------------------------------------------------------------------- #
@runtime_checkable
class StageWork(Protocol):
    """One deterministic stage's unit of work.

    Returns the `output_ref` to record, or raises to fail the step. The orchestrator neither
    knows nor cares what happens inside — that is the boundary, and it is why an eleven-stage
    pipeline needs no eleven-way `if` anywhere in this package.
    """

    def __call__(self, step_stage: str, item_key: str) -> str: ...


@dataclass
class FakeStageWork:
    """Succeeds, recording the call. `fail_on` injects a failure for one `(stage, item_key)`
    so retry and escalation paths can be exercised without a real stage."""

    calls: list[tuple[str, str]] = field(default_factory=list)
    fail_on: set[tuple[str, str]] = field(default_factory=set)
    fail_times: int = 1

    def __call__(self, step_stage: str, item_key: str) -> str:
        self.calls.append((step_stage, item_key))
        key = (step_stage, item_key)
        if key in self.fail_on and self.calls.count(key) <= self.fail_times:
            raise RuntimeError(f"injected failure in {step_stage} for {item_key}")
        return f"{step_stage}/{item_key}"


# --------------------------------------------------------------------------- #
# Workspace
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Workspace:
    """Storage-key layout from `docs/03 §2`, resolved to local paths.

    Only three of the classes matter to the orchestrator: the anchors it feeds as `last_frame`,
    the chain frames that carry a segment's serial dependency, and the per-attempt generation
    outputs. `gen/{clip_id}/{attempt}.mp4` includes the attempt deliberately — a retry that
    overwrote attempt 1 would destroy the rejected take that the repair ladder's evidence and
    the prompt ledger's QC correlation both need.
    """

    root: Path

    #: The film's ONE anchor ratio, as it appears in the anchor's file name.
    #:
    #: A film has a single output ratio, and keyframe mode inherits it from the anchors
    #: (`Capabilities.ratio_from_anchors`), so this is a per-FILM fact and not a per-call one.
    #: It was a `"16x9"` default on two separate methods, which is the reference project's ratio
    #: and was silently every film's: a 4:5 film had its frames cropped to 16:9 at ingest and the
    #: model correctly inherited 16:9 from the crop. The picture was right and the shape was
    #: wrong, which is the hardest kind of wrong to see.
    #:
    #: Set it from the same `AnchorFormat.name` that `IngestPipeline(fmt=...)` used, or the
    #: orchestrator looks for a file ingest never wrote — and `ensure_anchor` would then write an
    #: eleven-byte placeholder and the model would be sent that.
    anchor_ratio: str = "16x9"

    def anchor(self, asset_id: str, ratio: str | None = None) -> Path:
        return self.root / "anchors" / f"{asset_id}_{ratio or self.anchor_ratio}.png"

    def chain_frame(self, clip_id: str) -> Path:
        return self.root / "chain" / f"{clip_id}_last.png"

    def generation(self, clip_id: str, attempt: int) -> Path:
        return self.root / "gen" / clip_id / f"{attempt}.mp4"

    def film(self) -> Path:
        """The assembled master. One per job, so no attempt number: assembly is deterministic
        given the same accepted takes, and re-running it must overwrite rather than accumulate."""
        return self.root / "film" / "master.mp4"

    def ensure_anchor(self, asset_id: str, ratio: str | None = None) -> Path:
        path = self.anchor(asset_id, ratio)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"PNG-ANCHOR:" + asset_id.encode())
        return path


__all__ = [
    "FakeFrameInspector",
    "FakeQCJudge",
    "FakeStageWork",
    "FrameInspector",
    "InMemorySpecStore",
    "QCJudge",
    "SpecStore",
    "StageWork",
    "Workspace",
    "qc_pass",
    "qc_reject",
]
