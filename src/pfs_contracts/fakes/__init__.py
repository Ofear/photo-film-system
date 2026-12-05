"""Deterministic, offline, instant fakes for every protocol.

These are deliverables, not scaffolding. Nine sections build against them in parallel:
the QC engine needs no API key, the web app needs no backend, assembly needs no generated
clips.

Two design rules:
  1. DETERMINISTIC. No clocks, no randomness — ids derive from a hash of the request, so a
     test that passes once passes always.
  2. FAILURE INJECTION IS FIRST CLASS. Every real failure mode seen in the reference
     project is reproducible on demand: stalls, balance exhaustion, download hangs. Code
     that only ever meets the happy path breaks in production, and these failures are not
     hypothetical.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..domain.capabilities import MINIMAX_H3, Capabilities
from ..domain.enums import (
    EXCLUDING_TONES,
    CancelOutcome,
    GenMode,
    Severity,
    TaskStatus,
    Tone,
)
from ..domain.errors import BalanceExhausted, DownloadStalled
from ..domain.spec import ClipSpec
from ..domain.values import (
    BeatGrid,
    CancelResult,
    ClipCut,
    ModelPayload,
    Money,
    PersonFacts,
    PhotoFacts,
    PolicyFlag,
    Rendition,
    TaskRef,
    TaskState,
)


class Behaviour(StrEnum):
    """What the fake model should do. Named after the real failures they reproduce."""

    SUCCEED = "succeed"
    FAIL = "fail"
    STALL = "stall"  # RUNNING forever with a frozen updated_at (the 47-minute task)
    BALANCE_ERROR = "balance_error"  # HTTP 402 insufficient_balance_error (1008), hit 3x
    DOWNLOAD_HANG = "download_hang"  # urlretrieve froze at exactly 262144 bytes


#: Re-exported so every existing import keeps working. The definitions moved to
#: domain/errors.py because the REAL adapters raise them too, and importing a production
#: exception from a module named `fakes` reads as a mistake at every call site (S5, CCR-M-03).
BalanceExhausted = BalanceExhausted
FakeDownloadHang = DownloadStalled


@dataclass
class _Task:
    ref: TaskRef
    spec: ClipSpec
    polls: int = 0
    status: TaskStatus = TaskStatus.QUEUED


@dataclass
class FakeVideoModel:
    """A deterministic stand-in for a generation provider.

    Enforces `caps` on every submit, so a section building against this fake cannot
    accidentally write code that would be rejected by the real API (unsupported
    resolution, out-of-range duration, mixed modes).
    """

    id: str = "fake-h3"
    caps: Capabilities = field(default_factory=lambda: MINIMAX_H3)
    behaviour: Behaviour = Behaviour.SUCCEED
    polls_until_done: int = 2
    submitted: list[ClipSpec] = field(default_factory=list)
    #: What was `stage()`d, by attempt key. **The real adapter has `stage()` and this fake did
    #: not**, which is exactly how nothing noticing that `stage()` was never called survived to
    #: a live run: there was no method here to be left uncalled, so no test could observe it.
    #: A fake that is easier than reality is a lie every section inherits (`CLAUDE.md`).
    staged_payloads: dict[str, ModelPayload] = field(default_factory=dict)
    _tasks: dict[str, _Task] = field(default_factory=dict)

    # -- helpers ---------------------------------------------------------- #

    @staticmethod
    def _digest(spec: ClipSpec) -> str:
        payload = json.dumps(spec.model_dump(mode="json"), sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    # -- protocol --------------------------------------------------------- #

    def stage(self, clip_id: str, payload: ModelPayload) -> None:
        """Register a payload compiled with the real `ClipContext`, as the real adapter does.

        Present so a caller that forgets to stage is observable HERE, offline, instead of at
        $35-40 a film. The real adapter falls back to compiling from a default context; this
        fake records what it was given and nothing more.
        """
        self.staged_payloads[clip_id] = payload

    def submit(self, spec: ClipSpec) -> TaskRef:
        problems = self.caps.validate_request(
            spec.resolution,
            spec.duration_s,
            spec.mode,
            reference_images=len(spec.reference_images),
        )
        if problems:
            raise ValueError(f"{self.id} rejects request: {'; '.join(problems)}")
        wants_last = spec.mode is GenMode.KEYFRAME and spec.last_frame is not None
        if wants_last and not self.caps.last_frame:
            raise ValueError(f"{self.id} does not support last_frame")
        if self.behaviour is Behaviour.BALANCE_ERROR:
            raise BalanceExhausted("insufficient_balance_error (1008)")

        task_id = self._digest(spec)
        ref = TaskRef(
            provider_id=self.id,
            external_task_id=task_id,
            submitted_at="2026-01-01T00:00:00Z",
        )
        self._tasks[task_id] = _Task(ref=ref, spec=spec)
        self.submitted.append(spec)
        return ref

    def poll(self, ref: TaskRef) -> TaskState:
        task = self._tasks[ref.external_task_id]
        task.polls += 1

        if self.behaviour is Behaviour.STALL:
            # Frozen updated_at is the ONLY signal that distinguishes a stall from slow
            # progress. A stall detector that ignores it will wait forever.
            task.status = TaskStatus.RUNNING
            return TaskState(status=TaskStatus.RUNNING, updated_at_external="2026-01-01T00:00:00Z")

        if self.behaviour is Behaviour.FAIL and task.polls >= self.polls_until_done:
            task.status = TaskStatus.FAILED
            return TaskState(
                status=TaskStatus.FAILED,
                updated_at_external=f"2026-01-01T00:00:{task.polls:02d}Z",
                error="fake failure",
            )

        if task.polls >= self.polls_until_done:
            task.status = TaskStatus.SUCCEEDED
            return TaskState(
                status=TaskStatus.SUCCEEDED,
                updated_at_external=f"2026-01-01T00:00:{task.polls:02d}Z",
                output_url=f"fake://{ref.external_task_id}.mp4",
            )

        task.status = TaskStatus.RUNNING
        return TaskState(
            status=TaskStatus.RUNNING,
            updated_at_external=f"2026-01-01T00:00:{task.polls:02d}Z",
            progress=task.polls / self.polls_until_done,
        )

    def fetch(self, ref: TaskRef, dest: Path) -> Path:
        if self.behaviour is Behaviour.DOWNLOAD_HANG:
            raise FakeDownloadHang("stalled at 262144 bytes (task already succeeded server-side)")
        task = self._tasks[ref.external_task_id]
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Deterministic placeholder: conformance must not require a real decoder.
        body = b"FAKEMP4" + ref.external_task_id.encode() + b"\x00" * task.spec.duration_s
        dest.write_bytes(body)
        return dest

    def cancel(self, ref: TaskRef) -> CancelResult:
        task = self._tasks.get(ref.external_task_id)
        if task is None:
            return CancelResult(outcome=CancelOutcome.ALREADY_TERMINAL, detail="unknown task")
        if task.status.value not in self.caps.cancellable_states:
            # MiniMax cancels QUEUED only. The stall handler must read caps, not assume.
            return CancelResult(
                outcome=CancelOutcome.NOT_CANCELLABLE,
                detail=(
                    f"status {task.status.value!r} not in "
                    f"{sorted(self.caps.cancellable_states)}"
                ),
            )
        task.status = TaskStatus.CANCELLED
        return CancelResult(outcome=CancelOutcome.CANCELLED)

    def estimate_cost(self, spec: ClipSpec) -> Money:
        return self.caps.cost(spec.resolution, spec.duration_s)


@dataclass
class FakeLLMProvider:
    id: str = "fake-llm"
    responses: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def complete(
        self, prompt: str, schema: dict[str, Any], *, temperature: float = 0.2
    ) -> dict[str, Any]:
        self.calls.append(prompt)
        for key, canned in self.responses.items():
            if key in prompt:
                return canned
        return {k: f"fake-{k}" for k in schema.get("properties", {})}


@dataclass
class FakeVisionProvider:
    """Returns canned analyses keyed by filename stem, so a section can describe a whole
    fixture corpus without a vision model."""

    id: str = "fake-vision"
    analyses: dict[str, dict[str, Any]] = field(default_factory=dict)

    def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]:
        if image.stem in self.analyses:
            return self.analyses[image.stem]
        return {
            "people_count": 2,
            "faces_visible": True,
            "setting": "unknown",
            "activity": "standing",
            "objects": [],
            "on_image_text": [],
            "tone": "neutral",
            "quality_score": 0.8,
        }

    def people(self, image: Path) -> tuple[PersonFacts, ...]:
        data = self.analyze(image, {})
        return tuple(
            PersonFacts(descriptor=f"person {i}", faces_visible=bool(data.get("faces_visible")))
            for i in range(int(data.get("people_count", 0)))
        )


@dataclass
class FakePolicyEngine:
    """Excludes on tone and on topic, with the conservative bias applied.

    Two behaviours matter more than the matching, because they are the ones a consumer will
    accidentally rely on being absent:

      * **`tone is None` excludes.** An unclassified photo is not a safe photo (docs/05
        §2.1). A fake that let unknowns through would let every section build against a
        permissiveness the real engine does not have.
      * **Every flag carries a `reason`.** Gate A has to be able to say *"excluded: appears
        to be a memorial ceremony"*, so a fake that returned bare rule ids would let a UI
        ship with nowhere to get the sentence from.
    """

    pack_id: str = "fake-pack"
    excluded_topics: frozenset[str] = frozenset(
        {"memorial", "remembrance", "holocaust", "military_visit", "medical", "safety_drill"}
    )
    excluding_tones: frozenset[Tone] = EXCLUDING_TONES
    evaluated: list[str] = field(default_factory=list)

    def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
        self.evaluated.append(facts.photo_id)
        flags: list[PolicyFlag] = []
        if facts.tone is None:
            # Reported, NOT excluded (reversed 2026-08-20). The flag still exists because Gate A
            # should say "we could not read this one" -- it just does not decide for the user.
            flags.append(
                PolicyFlag(
                    rule_id="tone_unclassified",
                    severity=Severity.COSMETIC,
                    reason="the tone of this photo could not be classified — please take a look",
                    auto_excluded=False,
                )
            )
        elif facts.tone in self.excluding_tones:
            flags.append(
                PolicyFlag(
                    rule_id=f"tone_{facts.tone.value}",
                    severity=Severity.BLOCKING,
                    reason=f"excluded: reads as {facts.tone.value}, not celebratory",
                    auto_excluded=True,
                )
            )
        for topic in facts.topics:
            if topic in self.excluded_topics:
                flags.append(
                    PolicyFlag(
                        rule_id=f"topic_{topic}",
                        severity=Severity.BLOCKING,
                        reason=f"excluded: appears to show {topic.replace('_', ' ')}",
                        auto_excluded=True,
                    )
                )
        return tuple(flags)


@dataclass
class FakeAudioAnalyzer:
    id: str = "fake-audio"
    bpm: float = 120.0

    def analyze(self, track: Path) -> BeatGrid:
        beat = 60.0 / self.bpm
        return BeatGrid(
            bpm=self.bpm,
            downbeats_s=tuple(round(i * beat * 4, 3) for i in range(64)),
            section_boundaries_s=(0.0, 15.0, 45.0, 90.0),
            energy_peaks_s=(15.0, 90.0),
        )


@dataclass
class FakeEncoder:
    id: str = "fake-encoder"
    concats: list[list[Path]] = field(default_factory=list)
    assembled: list[tuple[ClipCut, ...]] = field(default_factory=list)

    def concat(self, clips: list[Path], audio: Path | None, dest: Path) -> Path:
        self.concats.append(list(clips))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"FAKECONCAT" + str(len(clips)).encode())
        return dest

    def ladder(self, master: Path) -> list[Rendition]:
        return [
            Rendition(resolution="2K", bitrate_kbps=12000, codec="h264", path=str(master)),
            Rendition(resolution="1080p", bitrate_kbps=6000, codec="h264", path=str(master)),
        ]

    def extract_last_frame(self, video: Path, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"FAKELASTFRAME:" + video.name.encode())
        return dest

    def extract_first_frame(self, video: Path, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"FAKEFIRSTFRAME:" + video.name.encode())
        return dest

    def assemble_cuts(
        self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int
    ) -> Path:
        """Satisfies `FilmAssembler`. Records the cut list so a caller's trim decisions are
        assertable without decoding anything.

        Writes the frame total rather than the clip count, because the whole point of the
        richer protocol is that a film's length is not implied by how many clips went into it.
        """
        self.assembled.append(tuple(cuts))
        dest.parent.mkdir(parents=True, exist_ok=True)
        frames = sum(0 if c.length is None else c.length for c in cuts)
        dest.write_bytes(b"FAKEFILM:" + f"{len(cuts)}items@{fps}fps={frames}f".encode())
        return dest


@dataclass
class FakeStorage:
    _data: dict[str, bytes] = field(default_factory=dict)

    def put(self, key: str, data: bytes) -> str:
        self._data[key] = data
        return key

    def get(self, key: str) -> bytes:
        return self._data[key]

    def signed_url(self, key: str, ttl_seconds: int = 3600) -> str:
        if key not in self._data:
            raise KeyError(key)
        return f"fake://signed/{key}?ttl={ttl_seconds}"

    def delete(self, key: str) -> None:
        self._data.pop(key, None)

    def exists(self, key: str) -> bool:
        return key in self._data


@dataclass
class FakeQueue:
    """In-memory queue with delay support, because polling steps re-enqueue themselves with
    `not_before`. `now` is advanced explicitly by tests — never read from a clock."""

    now: float = 0.0
    _topics: dict[str, deque[tuple[str, dict[str, Any], float]]] = field(
        default_factory=lambda: defaultdict(deque)
    )
    _seq: int = 0

    def enqueue(self, topic: str, payload: dict[str, Any], *, delay_s: float = 0.0) -> str:
        self._seq += 1
        mid = f"m{self._seq}"
        self._topics[topic].append((mid, payload, self.now + delay_s))
        return mid

    def dequeue(self, topic: str) -> tuple[str, dict[str, Any]] | None:
        q = self._topics[topic]
        for i, (mid, payload, ready) in enumerate(q):
            if ready <= self.now:
                del q[i]
                return mid, payload
        return None

    def ack(self, message_id: str) -> None:
        return None

    def oldest_ready_age_s(self, topic: str, *, now: float) -> float:
        """Age of the oldest READY message. 0.0 when the topic holds nothing ready.

        Only ready messages count: a message deliberately delayed with `not_before` is waiting
        by design, and counting it would make every polling step look like starvation.
        """
        ready = [r for _, _, r in self._topics[topic] if r <= now]
        return max((now - r for r in ready), default=0.0)

    def depth(self, topic: str) -> int:
        return len(self._topics[topic])

    def advance(self, seconds: float) -> None:
        self.now += seconds


__all__ = [
    "BalanceExhausted",
    "Behaviour",
    "DownloadStalled",
    "FakeAudioAnalyzer",
    "FakeDownloadHang",
    "FakeEncoder",
    "FakeLLMProvider",
    "FakePolicyEngine",
    "FakeQueue",
    "FakeStorage",
    "FakeVideoModel",
    "FakeVisionProvider",
]
