"""Value objects. Shapes are frozen by docs/02-INTERFACES.md §7."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .enums import (
    Amplitude,
    CameraVerb,
    CancelOutcome,
    EntryMode,
    GenMode,
    QCVerdict,
    Severity,
    Speed,
    TaskStatus,
    Tone,
)


class Frozen(BaseModel):
    """Base for immutable value objects. Contract types are data, never mutable state."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Money(Frozen):
    """Minor units only. Never a float — fractional-cent drift across thousands of
    generations is a reconciliation problem nobody wants to debug."""

    minor_units: int
    currency: str = "USD"

    def __add__(self, other: Money) -> Money:
        if other.currency != self.currency:
            raise ValueError(f"currency mismatch: {self.currency} vs {other.currency}")
        return Money(minor_units=self.minor_units + other.minor_units, currency=self.currency)

    @classmethod
    def from_usd(cls, usd: float) -> Money:
        return cls(minor_units=round(usd * 100))


class CameraMove(Frozen):
    verb: CameraVerb
    amplitude: Amplitude = Amplitude.MEDIUM
    speed: Speed = Speed.MODERATE
    ordinal: int = 0
    note: str = ""


class Prop(Frozen):
    """An object appearing in a clip.

    `entry` is load-bearing: V10 requires FROM_FRAME_EDGE for anything not already visible
    in the resolved first frame.
    """

    description: str
    entry: EntryMode
    is_brand_product: bool = False

    #: Whether a hand brings this object into frame. Splits a second meaning out of
    #: `FROM_FRAME_EDGE`, which had come to answer two questions at once: *where* the object
    #: comes from (outside the immutable first frame — the only thing V10 checks) and *what*
    #: brings it (a hand — which V10 never checked). Every prop in the reference corpus was
    #: hand-carried, so the two were never needed apart and the conflation left no mark.
    #:
    #: A swarm of documents entering from the frame edges satisfies V10 exactly and cannot be
    #: held by a hand. `docs/ccr/a-prop-can-arrive-without-a-hand-to-carry-it.md`.
    #:
    #: Defaults True, so every existing spec compiles the sentence it compiled before. Setting
    #: it False does NOT license describing the prop as already present — that is clip 19's
    #: failure and `entry` still refuses it.
    carried_by_hand: bool = True


class ConstraintSet(Frozen):
    """Boilerplate flags the compiler turns into prose. Each default earned its place by
    fixing a specific rejected clip."""

    no_speech: bool = True
    no_dissolve: bool = True
    no_freeze: bool = True
    no_text: bool = True
    no_looking_at_lens: bool = False
    no_autonomous_object_motion: bool = True
    policy_bans: tuple[str, ...] = ()


class PersonFacts(Frozen):
    descriptor: str  # "man in grey basketball t-shirt"
    faces_visible: bool


class PhotoFacts(Frozen):
    """The subset of AssetAnalysis the validators need. Supplied by the analysis stage."""

    photo_id: str
    setting: str  # "restaurant", "production_hall" — V2 compares these
    people: tuple[PersonFacts, ...] = ()
    objects: tuple[str, ...] = ()

    #: All optional, so no existing construction breaks. Added because S3 and S11 both
    #: independently reported that the single most decisive input to curation could not
    #: cross the shared type: a tone-only exclusion like `ceremony_somber` could otherwise
    #: fire only on a keyword fallback, which is the false-negative class AC-G-08 forbids.
    #: `tone is None` means unclassified and must EXCLUDE, never default to safe.
    tone: Tone | None = None
    caption: str = ""
    topics: tuple[str, ...] = ()
    text_in_image: tuple[str, ...] = ()

    @property
    def visible_people(self) -> tuple[PersonFacts, ...]:
        return tuple(p for p in self.people if p.faces_visible)


class FilmContext(Frozen):
    """Whole-film state needed for variety enforcement (V7)."""

    recent_families: tuple[str, ...] = ()  # most recent LAST
    family_counts: dict[str, int] = Field(default_factory=dict)
    total_clips: int = 0

    model_config = ConfigDict(frozen=True, extra="forbid")


class ResolvedFrameFacts(Frozen):
    """What is *actually* visible in the resolved first frame.

    Only available after the previous clip has been generated, which is why V10/V11 are
    DEFERRED. This is the whole reason the two-phase split exists.
    """

    objects_visible: tuple[str, ...] = ()
    people: tuple[PersonFacts, ...] = ()
    source: str = "resolved_frame"  # vs "source_photo" — V11 rejects the latter


class TaskRef(Frozen):
    provider_id: str
    external_task_id: str
    submitted_at: str  # ISO-8601; passed in, never generated inside contracts


class TaskState(Frozen):
    """`updated_at_external` is REQUIRED, not optional: stall detection depends on it.

    A reference task sat RUNNING for 47 minutes with no update while siblings finished in
    ~3 minutes. Without this field a stall is indistinguishable from slow progress.
    """

    status: TaskStatus
    updated_at_external: str
    progress: float | None = None
    error: str | None = None
    output_url: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED}


class CancelResult(Frozen):
    outcome: CancelOutcome
    detail: str = ""


class Violation(Frozen):
    """A validation-rule failure. `suggested_repair` is what the repair ladder consumes."""

    rule_id: str
    severity: Severity
    message: str
    suggested_repair: str = ""
    overridden: bool = False


class ModelPayload(Frozen):
    """A compiled, provider-ready request: the prompt text plus the exact request body.

    Attachments are **filesystem paths, not the transmitted data URIs**, and the body is
    reproducible from paths + prompt at submit time. docs/02 §7 originally said "the exact
    provider request body", which read literally means the base64 data URIs as sent — about
    5 MB per 2K anchor and ~10 MB per keyframe generation. Storing that per generation would
    make the Prompt Ledger unqueryable, and being queryable is the Ledger's entire value
    (docs/07 §5). S5 raised this and recommended the paths form; adopted, and §7 amended.

    `asserted_clauses` is what the compiler claimed is visible in the opening. V11 checks it
    against the resolved frame, and QC joins an outcome back to the exact words that caused it.
    """

    model_id: str
    mode: GenMode
    prompt: str
    body: dict[str, Any]
    resolution: str
    duration_s: int
    attachments: tuple[Path, ...] = ()
    asserted_clauses: tuple[str, ...] = ()

    @property
    def prompt_sha256(self) -> str:
        return hashlib.sha256(self.prompt.encode()).hexdigest()

    @property
    def body_sha256(self) -> str:
        payload = json.dumps(self.body, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()


class PolicyFlag(Frozen):
    """One policy verdict on one photo. Mirrors the `policy_flag` table in docs/03 §1.

    Policy SUPPLIES these; curation APPLIES them (docs/08 §3). The `reason` travels with
    the flag rather than living in whichever section renders it, because Gate A must show
    the user "excluded: appears to be a memorial ceremony" for an override to be a knowing
    act — an unexplained exclusion is one the user can only accept or fight blindly.
    """

    rule_id: str
    severity: Severity
    reason: str
    auto_excluded: bool = False
    overridden_by: str | None = None  # user id, recorded at Gate A


class BeatGrid(Frozen):
    bpm: float
    downbeats_s: tuple[float, ...] = ()
    section_boundaries_s: tuple[float, ...] = ()
    energy_peaks_s: tuple[float, ...] = ()


class Rendition(Frozen):
    resolution: str
    bitrate_kbps: int
    codec: str
    path: str


class ClipCut(Frozen):
    """One clip's contribution to a film, **in frames**.

    Frames, not seconds, and this is not a style choice: at 24 fps a frame is 41.67 ms while
    container durations are stored to 10 ms, so a seconds-based cut list is a quarter-frame away
    from wrong before it starts — and one frame is exactly the error AC-M1-08 is about.

    `src_in` is where to start inside the source. It exists because a film is not a list of whole
    clips: `docs/01 §8` may require a frame trimmed off the start of a chained clip, and a caller
    that cannot say so cannot get a stall-free film. Raised by S8.

    Note that the trim is a DECISION, not a constant — measure it. On the reference corpus the
    shared anchor frame turned out never to be duplicated (the model honours `first_frame` to
    ~3.5 rather than reproducing it), and trimming unconditionally cost 7.5 join points at
    `clip_15 -> clip_16b`, landing it in the unchained known-bad band it was meant to escape.
    """

    source: Path
    src_in: int = 0
    #: None means "to the end of the source".
    length: int | None = None
    #: A still held for `length` frames — the end card, whose frozen tail is CORRECT.
    is_still: bool = False


class QCMetric(Frozen):
    """One measured metric.

    `reason` is not decoration. **AC-G-01 grades the REASON, not the rejection** — rejecting for
    the wrong reason means the metric is coincidentally right and will misfire on new material.
    The repair ladder is keyed on it too: metric 6 failing because a prop never rendered takes a
    different first rung than metric 6 failing because a vapour build never happened. The corpus
    case is `clip_16b`, which must fail on `dead_hold_too_long` and NOT on `frozen_samples` —
    same metric family, same severity, and only the reason separates a correct verdict from a
    coincidental one. Raised by S7.

    `suppressed` records that a context override switched the metric off (e.g. `role == END_CARD`
    suppresses freeze metrics, because the end card's frozen tail is intentional). A suppressed
    metric is not a passing metric, and collapsing the two loses why a clip shipped.
    """

    name: str
    value: float
    threshold: float | None = None
    passed: bool = True
    severity: Severity = Severity.COSMETIC
    reason: str = ""
    detail: dict[str, float] = Field(default_factory=dict)
    suppressed: bool = False


class QCReport(Frozen):
    """One clip's whole QC result.

    Exists because three sections need to consume a verdict and none of them should assemble it
    from loose metrics: S6 decides advance / repair / escalate, S9 prices the regenerate dialog,
    S10 renders the escalation screen. Raised by S7.
    """

    clip_id: str
    verdict: QCVerdict
    metrics: tuple[QCMetric, ...] = ()
    repair_requests: tuple[str, ...] = ()
    contact_sheet: str | None = None

    @property
    def worst_severity(self) -> Severity:
        order = (Severity.COSMETIC, Severity.DEGRADING, Severity.BLOCKING)
        failed = [m.severity for m in self.metrics if not m.passed and not m.suppressed]
        return max(failed, key=order.index) if failed else Severity.COSMETIC

    @property
    def is_shippable(self) -> bool:
        """Severity ranking, not violation counting. Two flawed clips were deliberately kept in
        the reference film because every alternative broke a *harder* rule; an engine that counts
        violations rejects both."""
        return self.worst_severity is not Severity.BLOCKING

    @property
    def reasons(self) -> tuple[str, ...]:
        # Suppressed metrics are excluded here for the same reason they are excluded from
        # `worst_severity`: a context override means the metric does not apply, so surfacing it
        # would put "end_card" on the escalation screen as though it were a defect.
        return tuple(
            m.reason for m in self.metrics if not m.passed and not m.suppressed and m.reason
        )

    def find(self, name: str) -> QCMetric | None:
        return next((m for m in self.metrics if m.name == name), None)


class FrameSample(Frozen):
    """One decoded frame handed to a frame inspector.

    `index` and `timestamp_s` travel with the pixels so a defect is locatable — "headless at
    0.8s" rather than "headless somewhere". `frame` is deliberately untyped: contracts must not
    depend on numpy or PIL.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    index: int
    timestamp_s: float
    frame: Any = None


class FrameFinding(Frozen):
    """A per-frame observation from a model-backed metric (output safety, text integrity)."""

    frame_index: int
    timestamp_s: float
    code: str
    detail: str = ""
    severity: Severity = Severity.DEGRADING


class ActionPhase(Frozen):
    """A distinct beat of motion.

    Exists so V5 is checkable rather than aspirational: the freeze is idle time, so a
    duration above 5s must be justified by phases that actually fill it.
    """

    description: str
    approx_seconds: float

    @field_validator("approx_seconds")
    @classmethod
    def _positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("approx_seconds must be > 0")
        return v
