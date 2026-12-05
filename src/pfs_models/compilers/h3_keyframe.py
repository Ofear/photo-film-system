"""`H3KeyframeCompiler` — the official FL2VA three-field format.

This is the dialect that produced every accepted transition in the reference film from clip
11b onward. Its shape is fixed by the vendor:

    How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns
    with the 0.00-second mark of the target video; Picture 2 (from Shot 1) aligns with the
    S.SS-second mark of the target video.

    integrated_multimodal_description: [Shot 1] …
    overall_soundscape: …
    non_diegetic_music: N/A

The header is mandatory and the body is **free-form director's prose**. Hand-writing the
six-section full-reference schema instead produced a plasticky, rejected result (F11); free
prose inside `integrated_multimodal_description` beat every schema tried.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pfs_contracts.domain.enums import ClipRole, GenMode
from pfs_contracts.domain.spec import ClipContext, TransitionSpec
from pfs_contracts.domain.values import ModelPayload

from .. import prose

#: Text-bearing clips are forced here. Hebrew garbles at 768P and renders correctly at 2K,
#: and the reference project's Hebrew wordmark is the proof.
MAX_RESOLUTION = "2K"
DRAFT_RESOLUTION = "768P"


def alignment_header(duration_s: float) -> str:
    """The mandatory alignment header. Verbatim vendor format, including the two-decimal
    seconds — `batch_walk.py::header` is the version that actually shipped 23 clips."""
    return (
        "How the reference pictures align with the target video — Picture 1 (from Shot 1) "
        "aligns with the 0.00-second mark of the target video; Picture 2 (from Shot 1) "
        f"aligns with the {duration_s:.2f}-second mark of the target video."
    )


@dataclass
class H3KeyframeCompiler:
    """Compiles a `TransitionSpec` into an H3 keyframe-mode prompt.

    `resolution` is compiler state rather than a `compile()` argument because it is a
    model-specific decision: 768P for drafts at 1 credit/second, 2K for finals at 1.6, and
    2K unconditionally when the clip carries on-image text. `docs/02 §4` fixes the compile
    signature as `(spec, ctx)`, so the choice cannot live there.
    """

    model_id: str = "MiniMax-H3"
    mode: GenMode = field(default=GenMode.KEYFRAME, init=False)
    resolution: str = MAX_RESOLUTION
    ratio: str = "adaptive"  # keyframe mode locks to adaptive; output inherits the anchors

    # ------------------------------------------------------------------ #

    def compile(self, spec: TransitionSpec, ctx: ClipContext) -> ModelPayload:
        self._require_resolved_opening(spec, ctx)

        clauses: list[str] = []
        body = prose.join_sentences(self._body_sentences(spec, ctx, clauses))
        prompt = "\n\n".join(
            [
                alignment_header(spec.duration_s),
                f"integrated_multimodal_description: [Shot 1] {body}",
                f"overall_soundscape: {self._soundscape(spec)}",
                "non_diegetic_music: N/A",
            ]
        )
        prompt = prose.caps_latin_quoted(prompt)
        prose.self_check(prompt)

        resolution = self._resolution_for(spec)
        return ModelPayload(
            model_id=self.model_id,
            mode=GenMode.KEYFRAME,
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

    @staticmethod
    def _require_resolved_opening(spec: TransitionSpec, ctx: ClipContext) -> None:
        """Refuse to compile a chained clip from the source photo.

        V11's failure in prose form: 19b's opening was written from the original photo and
        H3 landed a man holding a wooden plaque that was never in it. A *chained* clip's opening
        must come from `ctx.prev_clip_ending` — the previous clip's real ending — so there is
        nothing to compile from without it.

        Position now answers only the question it can answer — *is there a predecessor at all* —
        and `ctx.chains_from_previous` answers the one it cannot. Reading chaining off "how far
        into the film are we" refused the first clip of every segment after the first, which is
        generated from its own source photo on purpose: that is what a boundary means, and it is
        what lets the segments generate in parallel.
        """
        index, _total = ctx.position_in_film
        if index > 1 and ctx.chains_from_previous and not ctx.prev_clip_ending:
            raise prose.ProseViolation(
                f"clip {index} of the film chains from its predecessor but has no "
                "ClipContext.prev_clip_ending; the opening must be compiled from the resolved "
                f"first frame, never from the source photo ({spec.from_photo!r})"
            )

    def _body_sentences(
        self, spec: TransitionSpec, ctx: ClipContext, clauses: list[str]
    ) -> list[str]:
        opening = [a for a in spec.people_actions if not a.continues_to_end]
        continuing = [a for a in spec.people_actions if a.continues_to_end]

        out = ["Live-action, cinematic.", self._opening_scene(ctx)]

        opening_sentence = prose.opening_actions_sentence(opening)
        if opening_sentence:
            out.append(opening_sentence)
        if spec.constraints.no_speech:
            out.append(prose.NO_SPEECH)
            clauses.append("no_speech")

        out.extend(prose.prop_sentence(p) for p in spec.props_entering)

        motivated = any(prose.is_eyeline(a.action) for a in opening)
        camera = prose.camera_sentence(spec.camera, motivated_by_eyeline=motivated)
        if camera:
            out.append(camera)
        if motivated:
            clauses.append("eyeline_motivated_camera")

        if spec.occluder is not None:
            out.extend(
                prose.occluder_sentences(
                    spec.occluder,
                    effect_budget_s=spec.effect_budget_s,
                    direction=self._direction(spec),
                    has_people=bool(spec.people_actions),
                )
            )
            clauses.extend(["occluder_full_coverage", "change_while_occluded"])

        if spec.role is ClipRole.END_CARD:
            # A frozen final second is CORRECT on an end card (AC-G-05). Suppressing the
            # no-hold clause here is deliberate; "fixing" it would break a good end card.
            out.append(prose.END_CARD_LANDING)
            clauses.append("end_card_lock")
        else:
            out.append(prose.landing_sentence(continuing))
            clauses.append("landing_in_motion")

        suppress = spec.role is ClipRole.END_CARD
        constraint_clauses = prose.constraint_clauses(spec.constraints, suppress_no_freeze=suppress)
        out.extend(constraint_clauses)
        if spec.constraints.no_freeze and not suppress:
            clauses.append("no_freeze")
        if spec.constraints.no_dissolve:
            clauses.append("no_dissolve")
        if not spec.constraints.no_text:
            out.append(prose.TEXT_INTEGRITY)
            clauses.append("text_integrity")
        return out

    @staticmethod
    def _opening_scene(ctx: ClipContext) -> str:
        if ctx.prev_clip_ending:
            return (
                "The shot begins exactly on the scene established by Picture 1: "
                f"{ctx.prev_clip_ending.rstrip('.')}."
            )
        return "The shot begins exactly on the scene established by Picture 1."

    @staticmethod
    def _direction(spec: TransitionSpec) -> str:
        """Screen direction for the occluder, borrowed from the camera's own note.

        An occluder that enters against the camera's direction of travel reads as an
        unmotivated object; sharing the direction is free and always at least plausible.
        """
        for move in sorted(spec.camera, key=lambda m: m.ordinal):
            found = prose.direction_in(move.note)
            if found:
                return found
        return "right"

    @staticmethod
    def _soundscape(spec: TransitionSpec) -> str:
        """Soundscape, always ending in the no-dialogue clause.

        H3 invents its own ambience on every generation and there is an audible tone jump at
        every splice regardless — but it will also invent *speech* if not told otherwise,
        which is the same fabrication as animating a mouth.
        """
        described = prose.ambience_sentence(spec.soundscape_kind, spec.soundscape)
        if described:
            return f"{described}. {prose.NO_SPEECH_AUDIO}"
        return prose.NO_SPEECH_AUDIO

    def _resolution_for(self, spec: TransitionSpec) -> str:
        """Force max resolution for any clip carrying on-image text.

        `no_text=False` means the spec deliberately renders lettering. Hebrew garbles at
        768P; the accepted Hebrew wordmark was generated at 2K.
        """
        if not spec.constraints.no_text:
            return MAX_RESOLUTION
        return self.resolution


__all__ = ["DRAFT_RESOLUTION", "MAX_RESOLUTION", "H3KeyframeCompiler", "alignment_header"]
