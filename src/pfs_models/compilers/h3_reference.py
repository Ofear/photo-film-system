"""`H3ReferenceCompiler` — reference mode (`reference_video` + `reference_image`).

A different dialect, not a variation. Reference mode has **no Picture 2**, so the whole
landing template is unavailable: there is no composition to narrow into. That is also why
reference mode always costs a visible join (measured 11.65 against keyframe's 2.6-3.7) — it
does not pin the first frame. It is chosen for what keyframe mode cannot do:

  * one take passing through more than two photos (up to 9 reference images),
  * a **style lock** to a take we already like, which text alone cannot reproduce
    (the same prompt regenerated lost a deliberate 2s hold and flipped the camera behind
    the runner),
  * an **identity lock** to a real face.

Format is plain prose with timestamped beats, not the three-field FL2VA shape. Timestamps
were once suspected of causing jump cuts; they do not — the version with `0-4s:` blocks has
the best cinematography in the reference project.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pfs_contracts.domain.enums import GenMode
from pfs_contracts.domain.spec import ClipContext, TransitionSpec
from pfs_contracts.domain.values import ActionPhase, ModelPayload

from .. import prose
from .h3_keyframe import MAX_RESOLUTION

STYLE_LOCK = (
    "Match Video 1 exactly for camera movement, camera height, pacing, lens feel, exposure "
    "and colour grade — Video 1 defines the visual style and the camera language of this "
    "shot, and the look must be indistinguishable from it."
)

#: Earlier takes flipped the camera behind the runner mid-shot. State the relationship once,
#: then forbid the opposite explicitly.
ONE_DIRECTION = (
    "The camera moves in one single consistent direction throughout the entire shot — it "
    "must never reverse its pan or dolly direction at any point."
)

IDENTITY_LOCK = (
    "Use the exact same face, head shape, skin tone and build as {images} — do not alter or "
    "invent a different face."
)

#: The same lock, written with the vendor's full-reference label. `H3ScriptCompiler` defines
#: `<Subject 1>` in `subject_definitions`, and a lock that named "Image 1" instead would point at
#: a label the prompt never introduced. See `h3_script._subject_definitions` for why the two
#: label families are not interchangeable.
IDENTITY_LOCK_SUBJECT = (
    "Use the exact same face, head shape, skin tone and build as {subject} — do not alter or "
    "invent a different face."
)

#: Reference mode's substitute for the landing template. The requirement is identical (no
#: idle time at the tail); only the anchor is missing.
ALIVE_AT_LAST_FRAME = (
    "The shot is still alive and moving at the very last frame — {items} — and there is no "
    "static hold at any point."
)

CONTINUITY_DIMENSIONS = (
    "This is a direct seamless continuation of Video 1: the same people, the same wardrobe, "
    "the same hour of day, the same colour grade, the same depth of field, film grain, "
    "camera height and ambient sound. The shot picks up at the exact moment Video 1 ends, "
    "with no visible reset and no relighting."
)


@dataclass
class H3ReferenceCompiler:
    """Compiles a `TransitionSpec` into an H3 reference-mode prompt.

    `reference_image_count` and `has_reference_video` describe the attachment set the
    generation worker resolved, because the prose must name `Image 1`/`Video 1` to lock to
    them and a lock that names an attachment that was not sent is worse than no lock.
    """

    model_id: str = "MiniMax-H3"
    mode: GenMode = field(default=GenMode.REFERENCE, init=False)
    resolution: str = MAX_RESOLUTION
    ratio: str = "16:9"  # reference mode does not inherit a ratio from anchors
    reference_image_count: int = 0
    has_reference_video: bool = False
    continues_previous_video: bool = False

    def compile(self, spec: TransitionSpec, ctx: ClipContext) -> ModelPayload:
        clauses: list[str] = []
        prompt = prose.join_sentences(self._sentences(spec, ctx, clauses))
        prompt = prose.caps_latin_quoted(prompt)
        prose.self_check(prompt)

        resolution = MAX_RESOLUTION if not spec.constraints.no_text else self.resolution
        return ModelPayload(
            model_id=self.model_id,
            mode=GenMode.REFERENCE,
            prompt=prompt,
            body={
                "model": self.model_id,
                "content": [{"type": "text", "text": prompt}],
                "resolution": resolution,
                "duration": spec.duration_s,
                "ratio": self.ratio,
            },
            resolution=resolution,
            duration_s=spec.duration_s,
            asserted_clauses=tuple(clauses),
        )

    # ------------------------------------------------------------------ #

    def _sentences(
        self, spec: TransitionSpec, ctx: ClipContext, clauses: list[str]
    ) -> list[str]:
        out = ["Live-action, cinematic, one single continuous take."]

        if self.has_reference_video:
            out.append(STYLE_LOCK)
            clauses.append("style_lock")
            if self.continues_previous_video:
                out.append(CONTINUITY_DIMENSIONS)
                clauses.append("enumerated_continuity")
        out.append(ONE_DIRECTION)
        clauses.append("one_direction")

        if self.reference_image_count:
            out.append(IDENTITY_LOCK.format(images=self._image_names()))
            clauses.append("identity_lock")

        if ctx.prev_clip_ending:
            out.append(f"The shot opens on {ctx.prev_clip_ending.rstrip('.')}.")

        opening = [a for a in spec.people_actions if not a.continues_to_end]
        opening_sentence = prose.opening_actions_sentence(opening)
        if opening_sentence:
            out.append(opening_sentence)
        if spec.constraints.no_speech:
            out.append(prose.NO_SPEECH)
            clauses.append("no_speech")

        out.extend(prose.prop_sentence(p) for p in spec.props_entering)

        beats = self._beat_lines(spec.phases)
        if beats:
            out.extend(beats)
            clauses.append("timestamped_beats")
        else:
            camera = prose.camera_sentence(spec.camera, motivated_by_eyeline=False)
            if camera:
                out.append(camera)

        if spec.occluder is not None:
            out.extend(
                prose.occluder_sentences(
                    spec.occluder,
                    effect_budget_s=spec.effect_budget_s,
                    has_people=bool(spec.people_actions),
                )
            )
            clauses.extend(["occluder_full_coverage", "change_while_occluded"])

        continuing = [a for a in spec.people_actions if a.continues_to_end]
        items = prose.action_items(continuing)
        # Reference mode has no Picture 2 to narrow into, so this clause is the ONLY defence
        # against an idle tail. With nobody in frame the scene itself carries the motion.
        out.append(
            ALIVE_AT_LAST_FRAME.format(items=items)
            if items
            else ALIVE_AT_LAST_FRAME.format(items="the scene still in motion")
        )
        clauses.append("alive_at_last_frame")

        out.extend(prose.constraint_clauses(spec.constraints, suppress_no_freeze=True))
        if spec.constraints.no_dissolve:
            clauses.append("no_dissolve")
        if not spec.constraints.no_text:
            out.append(prose.TEXT_INTEGRITY)
            clauses.append("text_integrity")

        soundscape = prose.ambience_sentence(spec.soundscape_kind, spec.soundscape)
        out.append(
            f"Audio: {soundscape}. {prose.NO_SPEECH_AUDIO}"
            if soundscape
            else f"Audio: {prose.NO_SPEECH_AUDIO}"
        )
        return out

    def _image_names(self) -> str:
        names = [f"Image {i + 1}" for i in range(self.reference_image_count)]
        if len(names) == 1:
            return names[0]
        return ", ".join(names[:-1]) + f" and {names[-1]}"

    @staticmethod
    def _beat_lines(phases: list[ActionPhase]) -> list[str]:
        """Phases as timestamped beats.

        The phases already exist to make V5 checkable (duration above 5s must be justified
        by beats that fill it), so reference mode gets its beat table for free — and a beat
        table was what caught design errors pre-spend in the reference project.
        """
        lines: list[str] = []
        cursor = 0.0
        for phase in phases:
            end = cursor + phase.approx_seconds
            lines.append(
                f"{_stamp(cursor)}-{_stamp(end)}s: {phase.description.rstrip('.')}."
            )
            cursor = end
        return lines


def _stamp(seconds: float) -> str:
    return str(int(seconds)) if float(seconds).is_integer() else f"{seconds:.1f}"


__all__ = [
    "ALIVE_AT_LAST_FRAME",
    "CONTINUITY_DIMENSIONS",
    "IDENTITY_LOCK",
    "ONE_DIRECTION",
    "STYLE_LOCK",
    "H3ReferenceCompiler",
]
