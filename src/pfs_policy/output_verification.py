"""Stage ⑩ metric 9 — verify the OUTPUT, not just the input (`docs/05 §3`).

The cheeseburger was never requested. The prompt said "burger box"; the model rendered the
contents, and the contents violated policy. So sampled frames of every generation are
re-checked against the same lexicons the prompt side used. A few VLM calls per clip against
$0.13/s of generation is not a cost worth optimising.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from pydantic import BaseModel, ConfigDict

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.values import FrameFinding
from pfs_contracts.validation.banned_verbs import find_banned_verb

from .content import content_ban_flags, dignity_flags, product_handling_flags
from .invariants import RULE_NEVER_FABRICATE_FACE, RULE_NEVER_FABRICATE_SPEECH
from .lexicon import find_phrase
from .packs import PolicyPackSpec
from .verdicts import PolicyDecision, PolicyFlag, PolicyVerdict, verdict

#: Frame-level evidence that a face was rendered.
FACE_LABELS: tuple[str, ...] = ("face", "faces", "human face", "portrait", "facial features")

#: Frame-level evidence of speech. A frame classifier reports the mouth, not a verb, so the
#: banned-verb list alone is not enough on this side.
SPEECH_LABELS: tuple[str, ...] = (
    "mouth open mid word",
    "mouth open speaking",
    "talking",
    "speaking",
    "mid sentence",
    "lip sync",
    "mouthing words",
)


class FrameObservation(BaseModel):
    """One sampled frame as described by the vision provider."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clip_id: str
    timestamp_s: float
    labels: tuple[str, ...] = ()
    caption: str = ""
    frame_index: int | None = None

    @property
    def texts(self) -> tuple[str, ...]:
        return tuple(t for t in (self.caption, *self.labels) if t)

    @property
    def where(self) -> str:
        """Locatable, per `FrameInspector`: "at 0.8s", not "somewhere in the clip"."""
        return f"{self.clip_id}@{self.timestamp_s:g}s"

    @classmethod
    def from_finding(cls, finding: FrameFinding, *, clip_id: str) -> FrameObservation:
        """Adapt one `FrameInspector` finding.

        The division of labour: the inspector RECOGNISES (a cheeseburger is not a numpy
        operation) and this section DECIDES. `code` becomes a label and `detail` the caption, so
        the pack lexicons read the inspector's words — which is what makes an inspector that
        reports "beef patty, melted cheese" without knowing the word "cheeseburger" still trip
        the co-occurrence ban.
        """
        return cls(
            clip_id=clip_id,
            timestamp_s=finding.timestamp_s,
            frame_index=finding.frame_index,
            labels=(finding.code,) if finding.code else (),
            caption=finding.detail,
        )


def verify_frame(
    pack: PolicyPackSpec,
    frame: FrameObservation,
    *,
    source_faces_visible: bool | None = None,
) -> tuple[PolicyFlag, ...]:
    """Policy flags for one frame.

    `source_faces_visible=False` means the source photo had no clearly visible face; a face
    in the output is then a fabricated one, which is the invariant this side can actually
    prove.
    """
    texts: Sequence[str] = frame.texts
    subject = frame.where
    flags: list[PolicyFlag] = [
        *content_ban_flags(pack, texts, subject_id=subject),
        *product_handling_flags(pack, texts, subject_id=subject),
        *dignity_flags(texts, subject_id=subject),
    ]
    speech = _speech_evidence(texts)
    if speech is not None:
        flags.append(
            PolicyFlag(
                rule_id=RULE_NEVER_FABRICATE_SPEECH,
                subject_id=subject,
                reason="the rendered frame shows a real person appearing to speak",
                evidence=speech,
                severity=Severity.DEGRADING,
                overridable=True,
            )
        )
    if source_faces_visible is False:
        face = _first_hit(texts, FACE_LABELS)
        if face is not None:
            flags.append(
                PolicyFlag(
                    rule_id=RULE_NEVER_FABRICATE_FACE,
                    subject_id=subject,
                    reason=(
                        "a face was rendered although no source photo showed a clearly "
                        "visible face"
                    ),
                    evidence=face,
                    severity=Severity.DEGRADING,
                    overridable=True,
                )
            )
    return tuple(flags)


def _speech_evidence(texts: Sequence[str]) -> str | None:
    hit = _first_hit(texts, SPEECH_LABELS)
    if hit is not None:
        return hit
    for text in texts:
        verb = find_banned_verb(text)
        if verb is not None:
            return f"matched {verb!r} in {text!r}"
    return None


def _first_hit(texts: Sequence[str], phrases: Sequence[str]) -> str | None:
    for text in texts:
        hit = find_phrase(text, phrases)
        if hit is not None:
            return f"matched {hit!r} in {text!r}"
    return None


def verify_frames(
    pack: PolicyPackSpec,
    frames: Iterable[FrameObservation],
    *,
    clip_id: str = "",
    source_faces_visible: bool | None = None,
) -> PolicyVerdict:
    """Verdict for a whole generation. One bad frame blocks the clip."""
    frames = tuple(frames)
    flags: list[PolicyFlag] = []
    for frame in frames:
        flags.extend(verify_frame(pack, frame, source_faces_visible=source_faces_visible))
    subject = clip_id or (frames[0].clip_id if frames else "")
    return verdict(subject, tuple(flags), blocked_as=PolicyDecision.BLOCK)


def observations_from_findings(
    findings: Iterable[FrameFinding], *, clip_id: str
) -> tuple[FrameObservation, ...]:
    return tuple(FrameObservation.from_finding(f, clip_id=clip_id) for f in findings)


def verify_inspection(
    pack: PolicyPackSpec,
    findings: Iterable[FrameFinding],
    *,
    clip_id: str,
    source_faces_visible: bool | None = None,
) -> PolicyVerdict:
    """Policy verdict over a `FrameInspector.inspect()` result — metric 9's decision half.

    Note what an empty finding list means here: no findings, so no violations, and the verdict
    is ALLOW. That is only sound because `FrameInspector` requires implementations to return no
    findings for an empty sample list — the fake that returned recorded findings for zero
    samples would have made this report CLEAN on a clip nobody looked at. Callers must not hand
    this an empty tuple as a shortcut for "not inspected"; an uninspected clip has no verdict.
    """
    return verify_frames(
        pack,
        observations_from_findings(findings, clip_id=clip_id),
        clip_id=clip_id,
        source_faces_visible=source_faces_visible,
    )
