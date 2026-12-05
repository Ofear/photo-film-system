"""Provider protocols. Every one ships with a fake and a conformance suite.

Sections consume dependencies as FAKES, never as another team's in-progress code. That is
what lets nine sections build simultaneously with no shared staging environment and no live
API key — only the model-adapter section needs one.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..domain.capabilities import Capabilities
from ..domain.spec import ClipContext, ClipSpec, TransitionSpec
from ..domain.values import (
    BeatGrid,
    CancelResult,
    ClipCut,
    FrameFinding,
    FrameSample,
    ModelPayload,
    Money,
    PhotoFacts,
    PolicyFlag,
    Rendition,
    TaskRef,
    TaskState,
)


@runtime_checkable
class VideoModel(Protocol):
    """A video generation provider.

    Implementations MUST:
      * expose accurate `caps` — the planner adapts from it and degrades loudly when it can't
      * return a `TaskState` carrying `updated_at_external` so stalls are detectable
      * treat `cancel()` as advisory: check `caps.cancellable_states` first
      * fetch in chunks with a timeout (an un-timed-out download hung forever at exactly
        262144 bytes while the task had already succeeded server-side)
    """

    id: str
    caps: Capabilities

    def submit(self, spec: ClipSpec) -> TaskRef: ...
    def poll(self, ref: TaskRef) -> TaskState: ...
    def fetch(self, ref: TaskRef, dest: Path) -> Path: ...
    def cancel(self, ref: TaskRef) -> CancelResult: ...
    def estimate_cost(self, spec: ClipSpec) -> Money: ...


@runtime_checkable
class LLMProvider(Protocol):
    """Structured completion. Output is JSON-schema constrained, never free text —
    the pipeline passes structure, and prose is only generated inside a compiler."""

    id: str

    def complete(
        self, prompt: str, schema: dict[str, Any], *, temperature: float = 0.2
    ) -> dict[str, Any]: ...


@runtime_checkable
class VisionProvider(Protocol):
    """Per-photo understanding. `tone` is a first-class output, not a derived score:
    a celebration film that includes a memorial photo is an incident, not a blemish."""

    id: str

    def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class BytesVisionProvider(Protocol):
    """A `VisionProvider` that can also analyze bytes it was handed directly.

    SEPARATE protocol rather than a new method on `VisionProvider`, because adding a member to
    a `runtime_checkable` Protocol is NOT additive even when the member has a body: `isinstance`
    compares the whole member set, so every existing implementation — `FakeVisionProvider`,
    `LLMVisionProvider`, `CachingVisionProvider` — would start failing its own conformance suite.
    Verified, not assumed; S2's CCR proposed it as additive and it is not.

    This follows the precedent already set by `FrameInspector`: when a consumer holds pixels
    rather than a path, it gets its own protocol instead of widening this one.

    Raised by S2, which holds bytes and a decoded image and never a path — originals live in
    object storage under a content-addressed key — so it was writing a scratch PNG per photo
    purely to satisfy the signature. Over a 148-photo corpus that is 148 pointless encodes.
    """

    id: str

    def analyze_bytes(self, data: bytes, schema: dict[str, Any]) -> dict[str, Any]: ...


def analyze_image(
    provider: VisionProvider | BytesVisionProvider,
    image: Path | bytes,
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Analyze a photo held as either a path or bytes, whatever the provider natively takes.

    A plain function, not a protocol member, so no implementation has to change to gain it.
    Bytes reach a Path-only provider through a temp file — the same fallback S2 hand-rolled,
    written once here instead of in every caller — and a path reaches a bytes-only provider by
    being read. A provider supporting both keeps its native path in both directions.
    """
    if isinstance(image, bytes):
        if isinstance(provider, BytesVisionProvider):
            return provider.analyze_bytes(image, schema)
        # Suffix matters: providers sniff the format, and some VLM endpoints reject a
        # declared-but-wrong content type rather than ignoring it.
        with tempfile.NamedTemporaryFile(suffix=_sniff_suffix(image)) as handle:
            handle.write(image)
            handle.flush()
            return provider.analyze(Path(handle.name), schema)

    if isinstance(provider, VisionProvider):
        return provider.analyze(image, schema)
    return provider.analyze_bytes(image.read_bytes(), schema)


def _sniff_suffix(data: bytes) -> str:
    """Format from magic bytes, because the caller no longer has a filename to trust."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"GIF8"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


@runtime_checkable
class PromptCompiler(Protocol):
    """Turns creative intent into provider-ready prose. THE ONLY PLACE PROSE IS WRITTEN.

    Declared in docs/02 §4 but never defined in code, so S5, S6, S7 and S12 were each about
    to invent their own shape for the thing the Prompt Ledger stores (S5, CCR-M-01).

    The boundary this enforces: the planner emits structure (`occluder.kind = CLOTH`), a
    compiler emits words. If a planner ever contains a sentence that reaches a model, or a
    compiler ever chooses a device, the boundary has leaked.
    """

    model_id: str

    def compile(self, spec: TransitionSpec, ctx: ClipContext) -> ModelPayload: ...


@runtime_checkable
class PolicyEngine(Protocol):
    """Policy verdicts on one photo.

    Added after S3 and S11 both reported the same gap: docs/08 §3 tells analysis to consume
    policy "via protocol (fake in Wave 1)" and tells policy it "supplies verdicts; S3
    applies them", but no such protocol existed — so both sections were about to invent
    their own shape and Wave 3 integration would have been a rewrite instead of a swap.

    The split is load-bearing: this decides what MAY NOT be used; curation decides which of
    the allowed photos to pick. An engine that ranked, or a ranker that excluded, would put
    the memorial-photo decision in the wrong place.
    """

    pack_id: str

    def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]: ...


@runtime_checkable
class FrameInspector(Protocol):
    """Model-backed inspection of DECODED frames from one clip.

    Metrics 1-8 and 11 are arithmetic; metrics 9 (output safety) and 10 (text integrity) are not
    — recognising a cheeseburger, a headless person, or garbled Hebrew is not a numpy operation.
    `VisionProvider` is shaped for per-photo analysis from a Path, so QC would have had to write
    ~40 PNGs to disk per generation and lose the frame indices that make a defect locatable
    ("headless at 0.8s", not "headless somewhere"). Raised by S7.

    Implementations MUST return no findings for an empty sample list. S7's conformance suite
    caught a fake returning recorded findings for zero samples, which would have let metrics 9
    and 10 report CLEAN on a clip nobody looked at — the worst possible failure for a safety
    check, because it is invisible.
    """

    id: str

    def inspect(self, samples: Sequence[FrameSample]) -> tuple[FrameFinding, ...]: ...
    def read_text(self, samples: Sequence[FrameSample]) -> tuple[FrameFinding, ...]: ...


@runtime_checkable
class AudioAnalyzer(Protocol):
    def analyze(self, track: Path) -> BeatGrid: ...


@runtime_checkable
class Encoder(Protocol):
    """Assembly. Note that `-c copy` will NOT trim these outputs (single keyframe), so
    implementations must re-encode and therefore need a real H.264 encoder present.

    `concat` is deliberately literal: whole clips, in order. It does NOT silently trim. A method
    that quietly edits its input is worse than a limited one — a caller asking for "these clips,
    joined" would get a film one frame per join shorter than what it handed over, and the only
    place that surfaces is a frame-count mismatch nobody is looking for.

    Which means `concat` alone cannot produce a shippable film. Use `FilmAssembler` for that.
    """

    def concat(self, clips: list[Path], audio: Path | None, dest: Path) -> Path: ...
    def ladder(self, master: Path) -> list[Rendition]: ...
    def extract_last_frame(self, video: Path, dest: Path) -> Path: ...
    def extract_first_frame(self, video: Path, dest: Path) -> Path: ...


@runtime_checkable
class FilmAssembler(Protocol):
    """Renders a frame-accurate cut list. The capability `Encoder.concat` cannot express.

    SEPARATE protocol rather than a fifth method on `Encoder`, per AC-C-08: `Encoder` is
    `runtime_checkable`, so adding a member breaks every existing implementation's `isinstance`
    even with a body. Here that separation earns its keep twice over — an implementation must
    now *opt in* to claiming it can assemble a film, instead of inheriting a method that silently
    does the wrong thing, and the method is named `assemble_cuts` rather than `assemble` so it
    cannot collide with the richer native entry points implementations already have.

    Raised by S8, whose measured finding is why this exists: with only `concat`, a caller holding
    the protocol gets a film with a potential stall at every join, and AC-M1-08 — "the criterion
    that matters most" — grades exactly that. `concat` also cannot express the end card (a still
    held for N frames), the music bed's offset (the reference film's song starts at frame 730,
    not zero), or per-item ambience gain.
    """

    def assemble_cuts(
        self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int
    ) -> Path: ...


@runtime_checkable
class Storage(Protocol):
    def put(self, key: str, data: bytes) -> str: ...
    def get(self, key: str) -> bytes: ...
    def signed_url(self, key: str, ttl_seconds: int = 3600) -> str: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...


@runtime_checkable
class Queue(Protocol):
    def enqueue(self, topic: str, payload: dict[str, Any], *, delay_s: float = 0.0) -> str: ...
    def dequeue(self, topic: str) -> tuple[str, dict[str, Any]] | None: ...
    def ack(self, message_id: str) -> None: ...
    def depth(self, topic: str) -> int: ...

    def oldest_ready_age_s(self, topic: str, *, now: float) -> float:
        """Age of the oldest ready message, or 0.0 when empty.

        Depth is NOT a substitute, and this is precisely the failure the queue-starvation alert
        exists to catch: a queue whose consumers have all died holds a CONSTANT depth while
        nothing progresses — depth looks flat, error rate is zero, latency is zero because
        nothing is attempted. Age is the only signal separating "idle" from "starved".

        `now` is passed in rather than read from a clock, matching the rule that time is advanced
        explicitly by tests. Raised by S12.

        The body below is a REFERENCE ANSWER, not a free default: `Queue` is a structural
        Protocol, so an implementation that omits this method fails `isinstance` and its
        conformance suite rather than silently inheriting 0.0. That is the intended behaviour —
        a queue that always answers "nothing is old" would disable the starvation alert while
        looking healthy, which is the exact failure this method exists to detect.
        """
        return 0.0


__all__ = [
    "AudioAnalyzer",
    "BytesVisionProvider",
    "Encoder",
    "FilmAssembler",
    "FrameInspector",
    "LLMProvider",
    "PolicyEngine",
    "PromptCompiler",
    "Queue",
    "Storage",
    "VideoModel",
    "VisionProvider",
    "analyze_image",
]
