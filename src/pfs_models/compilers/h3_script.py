"""`H3ScriptCompiler` — reference mode from a **written scene**, with no pattern to fill in.

The other two compilers read structure. `H3KeyframeCompiler` needs an `Occluder`, a
`DeviceFamily`, a list of `CameraMove`s and a list of `PersonAction`s, because a transition
between two photographs has a small number of mechanisms that work and a long list that fail,
and the planner has to choose from the working set. `H3ReferenceCompiler` needs a take to lock
a style to.

A written scene is a different problem. The author already said what happens. Asking them to
re-express it as `OccluderKind.CLOTH` plus four `CameraMove`s would be asking them to translate
their own scene into a vocabulary built for a job they are not doing — and would lose whatever
they meant that the vocabulary has no word for.

So this compiler reads the words. It sends the scene, the film's shape and the standing craft
rules to an `LLMProvider` under a JSON schema, and turns what comes back into a prompt.

**Where the guarantee actually lives.** Not in the instruction. The model is told the rules
because telling it makes a good result far more likely, but it is not trusted:
`prose.self_check` runs on the finished prompt and RAISES, exactly as it does for the two
hand-written compilers. A language model is precisely as capable of writing F1 as a human is,
and F1 cost the reference project 2.7 frozen seconds on a 6.6-second clip.

`_write` retries once with the violation quoted back, because a model usually fixes a named
mistake when told, and one retry is cheap next to a paid generation. The retry is a
convenience. The gate is the guarantee. If the second attempt also trips a gate, the compile
fails and nothing is spent.

**Reference mode has no Picture 2**, so there is no alignment header and no landing template
here — there is no composition to narrow into. It also means no anchors at all, which is why a
scripted clip is always a segment head
(`docs/ccr/reference-mode-and-anchors-cannot-both-exist.md`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pfs_contracts.domain.enums import ClipRole, GenMode
from pfs_contracts.domain.spec import ClipContext, TransitionSpec
from pfs_contracts.domain.values import ModelPayload
from pfs_contracts.protocols import LLMProvider

from .. import prose
from .h3_keyframe import DRAFT_RESOLUTION, MAX_RESOLUTION
from .h3_reference import IDENTITY_LOCK_SUBJECT

#: What the model must return. Four fields, because the prompt has four jobs and a single
#: free-text blob cannot be checked, reordered or partially rejected.
SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["shot", "camera", "sound", "music"],
    "properties": {
        "shot": {
            "type": "string",
            "description": (
                "The scene as filmed, in continuous director's prose. Present tense. Say what "
                "is in frame, who is in it, what each visible person is physically doing, and "
                "what changes across the shot. No timestamps and no beat labels."
            ),
        },
        "camera": {
            "type": "string",
            "description": (
                "One or two sentences on the camera. Name the SHOT SIZE first -- wide, "
                "over-the-shoulder, medium, close -- then where the camera is, how it moves "
                "and at what speed. One continuous move at one steady speed. The shot size "
                "decides how much of the brief is visible at all, so choose it from what has "
                "to be in frame."
            ),
        },
        "sound": {
            "type": "string",
            "description": (
                "One sentence naming the DIEGETIC ambience -- room tone, footsteps, paper, "
                "notification tones: sound that exists in the room and the people could hear. "
                "Never the score."
            ),
        },
        "music": {
            "type": "string",
            "description": (
                "The NON-DIEGETIC score -- music only the audience hears, which nobody in the "
                "scene can. Name instrumentation, tempo and how it develops; no mood words. "
                "Write exactly 'N/A' when the brief asks for no score."
            ),
        },
        "notes": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Anything in the brief that could not be honoured, for the operator.",
        },
    },
}

#: The craft rules, stated to the model. Every one is a failure that was paid for, and each is
#: also enforced afterwards by a gate that does not care what the model was told.
RULES = """\
Rules for the description you write. Each of these comes from a real failure.

1. NOBODY SPEAKS. No dialogue, no mouth forming words, no "says", "asks", "tells", "explains" \
or any other speech verb, even when the brief contains dialogue. A model asked for speech \
produces a person whose mouth moves out of sync with nothing. When a brief has dialogue, \
convert the exchange into physical action and an EYELINE -- one person turns to look at \
another, hands over a document, gestures at a screen. The meaning survives; the speech does not.
2. NEVER write that anything settles into, matches, holds on or freezes into a final \
composition. One sentence of that kind caused every freeze in the reference project. Describe \
motion that is STILL HAPPENING at the last frame instead.
3. NEVER use light, colour, brightness, atmosphere or a claim of continuity to change place. \
"the light brightens into", "the world transforms", "dissolves into", "physically connected \
to" are all read as a cross-dissolve. If a place has to change, a solid opaque surface must \
physically cover the lens while it happens.
4. ONE continuous take from ONE camera. The camera never cuts, never jumps and never re-frames \
in a single step. Do not divide the shot into timed beats: a beat boundary written at an exact \
second became a shot change in two separate takes.
5. ONE steady speed. Nothing slows down, pauses or stalls in the middle of a move.
6. Name at most three distinct HUMAN ACTIONS happening at once. A brief listing eleven \
simultaneous activities gets eight of them dropped, and which eight is not your choice. This \
limit counts people doing different things -- it does NOT count a crowd of similar repeated \
objects. Twenty floating windows, a wall of folders, a swarm of alerts are ONE thing described \
once, and there can be as many of them as the brief wants. Reading the limit as a cap on \
objects too is how a brief asking for overload came back calm: the crowd is what the overload \
IS.
7. Do not describe on-screen text, captions, titles or subtitles. Text is added in the edit, \
because the model garbles it.
8. Only describe faces that the reference images actually show. Do not invent a face, and do \
not describe a recognisable real person who is not in the references.
9. NEVER write that a person is still, motionless, almost still, frozen, or holds a position, \
and never write that nothing moves. A model given "still" produces IDLE TIME, and idle time at \
the end of a clip is a frozen tail: one seven-second shot written this way came back 36% frozen, \
and another came back with a median frame-to-frame motion of 0.51 against a normal 4.36. When \
the brief asks for LESS movement, write SMALL CONTINUOUS movement instead -- a hand rising \
slowly to the forehead, shoulders settling, a slow breath, a slow blink, fingers easing off a \
key. Something visible must still be moving at the very last frame.
10. When the brief says something STOPS -- "the chaos stops", "every window freezes", "the noise \
falls away" -- that is a statement about the THINGS IN THE SHOT, not about the shot. Let the \
named things hold still, and then say plainly what is still moving: the person, their breath, \
their eyes, the camera. A shot in which nothing at all moves is a frozen clip whatever the \
brief called it.
11. ALWAYS name the shot size, and pick it from what has to be VISIBLE, not from what is \
interesting. A close-up on one face holds a face and nothing else: everything the brief put \
around that person is outside the frame, and the shot reads calm however crowded the brief \
was. If the brief needs the room, the desk, the stacks and the screens all at once, that is a \
WIDE or over-the-shoulder shot. Describing a hand, a brow and a blink pulls the framing to a \
portrait even when nothing asked for one -- so when the brief is about volume, keep the face \
small and let the room fill the frame.
12. A reference image is a LOOK, never a LAYOUT. Several of these references are storyboard \
panels or poster mock-ups: flat labels in a straight column down one side, a straight row \
along the bottom, everything squared to the frame and evenly spaced. Take the place, the \
person, the palette and the mood from them, and do NOT reproduce that arrangement -- a grid \
of tidy labels is a slide, not a film, and it looks ordered exactly where the brief wants \
mess. Overload is DISORDER: different sizes, different distances from the lens, tilted at \
different angles, overlapping and hiding parts of each other, some pushed half out of the \
frame edge, sitting at every depth from just off the lens to far across the room."""


@dataclass
class H3ScriptCompiler:
    """Compiles a scripted `TransitionSpec` into an H3 reference-mode prompt.

    `llm` has **no default**, for the same reason `build_runtime` has no default `model`: this
    one makes a paid call to a provider, and a composition root that quietly defaulted to a
    real one would spend money on import.
    """

    llm: LLMProvider
    model_id: str = "MiniMax-H3"
    mode: GenMode = field(default=GenMode.REFERENCE, init=False)
    resolution: str = MAX_RESOLUTION
    #: Reference mode does not take its ratio from anchors, because it has none. So unlike the
    #: keyframe compiler this is a real choice, and it is the caller's: `4:5` for a LinkedIn
    #: teaser, `9:16` for a vertical cut. H3 has no `4:5` preset, and `adaptive` reads the ratio
    #: off the first reference image instead -- 0.8 is inside its allowed 0.4-2.5 range.
    ratio: str = "adaptive"
    temperature: float = 0.4
    #: One retry after a gate trips. Two attempts total. See the module docstring: the retry is
    #: a convenience and the gate is the guarantee.
    max_attempts: int = 2

    def compile(self, spec: TransitionSpec, ctx: ClipContext) -> ModelPayload:
        if not spec.is_scripted:
            raise prose.ProseViolation(
                "H3ScriptCompiler needs a scripted spec — one carrying scene_text or "
                "reference_asset_ids. Route a photo-to-photo transition to H3KeyframeCompiler, "
                "which knows the occluder vocabulary this compiler deliberately does not"
            )

        clauses: list[str] = []
        prompt = self._write(spec, ctx, clauses)
        resolution = self._resolution_for(spec)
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

    def _write(self, spec: TransitionSpec, ctx: ClipContext, clauses: list[str]) -> str:
        """Ask, assemble, gate. Retry once with the violation named."""
        last: prose.ProseViolation | None = None
        for _attempt in range(self.max_attempts):
            answer = self.llm.complete(
                self._instruction(spec, ctx, previous_failure=last),
                SCENE_SCHEMA,
                temperature=self.temperature,
            )
            candidate = self._assemble(spec, answer, list(clauses))
            try:
                prose.self_check(candidate)
            except prose.ProseViolation as violation:
                last = violation
                continue
            clauses[:] = self._assert_clauses(spec, answer)
            return candidate
        assert last is not None  # the loop only exits early on success
        raise prose.ProseViolation(
            f"the scene for {spec.from_photo!r} still trips a prose gate after "
            f"{self.max_attempts} attempts, so nothing was submitted: {last}"
        )

    def _instruction(
        self,
        spec: TransitionSpec,
        ctx: ClipContext,
        *,
        previous_failure: prose.ProseViolation | None,
    ) -> str:
        index, total = ctx.position_in_film
        parts = [
            "You are writing the description of ONE shot for a video generation model.",
            f"This is shot {index} of {total} in the finished film, and it runs "
            f"{spec.duration_s} seconds.",
        ]
        identity_count = len(spec.identity_asset_ids)
        if identity_count:
            # Identity images LEAD the list by contract (`_identity_references_lead`), so they
            # can be named positionally without counting. The labels are the vendor's, not ours:
            # the assembled prompt defines <Subject 1> and <Subject 2> in `subject_definitions`,
            # and the writer has to use the SAME names or its prose refers to nothing.
            parts.append(
                "<Subject 1> is the one person this film follows, in every shot of the film. "
                "Use that label when you mean her."
            )
        if self._look_subject(spec):
            parts.append(
                f"{self._look_subject(spec)} is the PLACE -- the room, the wardrobe, the light "
                "and the colour. It is a flat poster mock-up, not a frame of the film, so take "
                "the look from it and never its layout."
            )
        if not spec.reference_asset_ids:
            parts.append(
                "No reference image is supplied for this shot, so the words carry the whole look."
            )
        if spec.continues_previous:
            parts.append(
                "<Video 1> is the shot immediately before this one, and this shot CONTINUES IT "
                "with no cut. Write the opening as the direct carry-on of that shot: the same "
                "person in the same seat in the same room, the same light, and everything that "
                "had already piled up around her still there. Do not re-establish the scene and "
                "do not describe it as if the viewer were seeing it for the first time. "
                + SAME_SCENE_AS_BEFORE
            )
        if spec.role is ClipRole.END_CARD:
            # The one place a frozen tail is CORRECT. `_assemble` suppresses the no-freeze
            # clause for it too, so the two halves must agree or the model gets a contradiction.
            parts.append(
                "This is the film's END CARD. Here, and only here, the shot may come to rest."
            )
        parts.append("THE SCENE, in the author's own words:\n\n" + spec.scene_text.strip())
        bans = prose.constraint_clauses(spec.constraints, suppress_no_freeze=True)
        if bans:
            parts.append("This film also forbids:\n" + "\n".join(f"- {b}" for b in bans))
        parts.append(RULES)
        if previous_failure is not None:
            parts.append(
                "Your previous answer was REJECTED by an automatic check and was not used. "
                f"The reason was: {previous_failure}\nRewrite it so that this cannot be said "
                "again. Do not argue with the check."
            )
        return "\n\n".join(parts)

    def _assemble(self, spec: TransitionSpec, answer: dict[str, Any], clauses: list[str]) -> str:
        """The model's three fields plus the standing boilerplate. Assembled HERE rather than
        asked for as one blob, so the clauses that must be present cannot be omitted by a model
        having an off day."""
        shot = str(answer.get("shot", "")).strip()
        camera = str(answer.get("camera", "")).strip()
        sound = str(answer.get("sound", "")).strip() or "the natural ambience of the location"
        music = str(answer.get("music", "")).strip() or "N/A"

        # The clause order and the flag-gating both match the other two compilers exactly.
        # `constraint_clauses` already emits no-freeze, no-dissolve and no-text from the
        # `ConstraintSet`, so adding any of them here again duplicated the sentence in the
        # prompt. Speech is the one it does NOT read, which is why both hand-written compilers
        # add it separately -- and gated on the flag, not unconditionally: every rule is
        # overridable by a human at Gate B, and this compiler is not the place to re-litigate
        # that (`validation.rules`, "we are not the model").
        # The identity lock and the continuity clause go in the PROMPT, not only in the
        # instruction to the writer. The writer LLM and the video model are different models
        # reading different text: telling the writer "keep the same face" shapes its prose, and
        # shaped prose is not an instruction. H3 only ever sees what is assembled here.
        identity = (
            IDENTITY_LOCK_SUBJECT.format(subject=self._subject(1))
            if spec.identity_asset_ids
            else ""
        )
        body = prose.join_sentences(
            [
                shot,
                camera,
                identity,
                SAME_SCENE_AS_BEFORE if spec.continues_previous else "",
                # Reference mode has no Picture 2, so the landing template is unavailable --
                # there is no composition to narrow into. `constraint_clauses` carries the
                # no-freeze requirement instead, and END_CARD suppresses it.
                *prose.constraint_clauses(
                    spec.constraints, suppress_no_freeze=spec.role is ClipRole.END_CARD
                ),
                prose.NO_SPEECH if spec.constraints.no_speech else "",
            ]
        )
        prompt = "\n\n".join(
            [p for p in (
                self._subject_definitions(spec),
                self._summary(spec),
                self._retention_analysis(spec),
                f"detailed_description:\nLive-action, cinematic.\n[Shot 1] {body}",
                f"overall_soundscape: {sound}",
                f"non_diegetic_music: {music}",
            ) if p]
        )
        return prose.caps_latin_quoted(prompt)

    # ------------------------------------------------------------------ Ref2VA sections
    #
    # Reference mode has its OWN prompt shape, and we were sending the wrong one. The vendor's
    # guide (`skills/h3-prompt-writing/references/ref-en.txt`) gives full-reference mode six
    # named sections -- `subject_definitions`, `summary`, `retention_analysis`,
    # `detailed_description`, `overall_soundscape`, `non_diegetic_music` -- while
    # `integrated_multimodal_description` belongs to the TEXT and KEYFRAME modes. We emitted the
    # keyframe field name for every reference-mode clip.
    #
    # Two things follow, and the second is why this rewrite is worth the churn:
    #
    # 1. The labels are `<Picture N>`, `<Subject N>`, `<Video N>`. We wrote "Image 1". The guide
    #    is explicit -- *"Keep reference labels consistent (e.g. <Picture 1>, <Video 1>,
    #    <Audio 1>) across every section"* -- so our prose about the references was very likely
    #    not bound to the references at all.
    # 2. `<Picture N>` and `<Subject N>` mean DIFFERENT things. `<Picture N>` is *"a reference
    #    image used as a concrete target frame or shot-planning anchor"*; `<Subject N>` is
    #    reusable visible content, and *"if an image is used only to define a character, scene,
    #    costume, or style, do not create a standalone picture entry"*. Every image we send is a
    #    character or a look -- so every one of them is a Subject citing its Picture. Calling
    #    them all "Image N" left the model to guess, and it guessed ANCHOR: the reviewer's
    #    storyboard panels came back with their flat poster layout reproduced.
    #
    # `retention_analysis` is the part craft rule 12 was written by hand to imitate.
    # `weak_reference` is a fixed vendor value meaning *"Only broad similarity in style,
    # category, composition, or atmosphere is retained"* -- exactly "look, not layout", in one
    # word the model was trained on.

    @staticmethod
    def _picture(n: int) -> str:
        return f"<Picture {n}>"

    @staticmethod
    def _subject(n: int) -> str:
        return f"<Subject {n}>"

    def _identity_subject(self, spec: TransitionSpec) -> str | None:
        return self._subject(1) if spec.identity_asset_ids else None

    def _look_subjects(self, spec: TransitionSpec) -> tuple[str, str] | None:
        """The look references split into TWO subjects: wardrobe, and setting.

        One blanket subject marked `weak_reference` was too blunt, and the owner caught it on a
        real take: *"the scene background is like an office ... the clothes are different and
        the accessories, and the clinical background"*. `weak_reference` is the vendor's marker
        for *"only broad similarity in style, category, composition, or atmosphere is
        retained"* -- so asking the model to drop the storyboard's LAYOUT also gave it
        permission to drop the sage-green shirt, the CLINICAL RESEARCH UNIT signage and the
        plants, and it took that permission. The result was a generic grey corporate office.

        The layout is one property of a reference; the wardrobe and the room are others. Naming
        them separately lets each carry its own marker: wardrobe and setting `fully_preserved`,
        with the poster arrangement excluded in the definitions rather than by weakening
        everything.
        """
        looks = spec.reference_asset_ids[len(spec.identity_asset_ids) :]
        if not looks:
            return None
        base = 2 if spec.identity_asset_ids else 1
        return self._subject(base), self._subject(base + 1)

    def _look_subject(self, spec: TransitionSpec) -> str | None:
        """The wardrobe subject, kept for the writer instruction which names only one."""
        pair = self._look_subjects(spec)
        return pair[0] if pair else None

    def _subject_definitions(self, spec: TransitionSpec) -> str:
        lines: list[str] = []
        identity_count = len(spec.identity_asset_ids)
        who = self._identity_subject(spec)
        if who:
            pictures = ", ".join(self._picture(n) for n in range(1, identity_count + 1))
            lines.append(
                f"{who} is the one person this film follows, shown in {pictures}: the same face, "
                "head shape, skin tone and build in every shot of the film."
            )
        pair = self._look_subjects(spec)
        if pair:
            wardrobe, setting = pair
            pictures = ", ".join(
                self._picture(n)
                for n in range(identity_count + 1, len(spec.reference_asset_ids) + 1)
            )
            lines.append(
                f"{wardrobe} is what the coordinator WEARS as shown in {pictures}: the exact "
                "same garment, colour, cut, collar and sleeves, and the same accessories, in "
                "every shot of the film."
            )
            lines.append(
                f"{setting} is the PLACE as shown in {pictures}: the same room, its signage, "
                "furniture, plants, wall colours, glass, light and colour palette. The flat "
                "poster ARRANGEMENT of those images -- labels lined up in a column and a row -- "
                f"is not part of {setting} and is never reproduced."
            )
        if spec.continues_previous:
            lines.append(
                "<Video 1> is the shot immediately before this one in the same film, and this "
                "shot continues it without a cut."
            )
        if not lines:
            return ""
        return "subject_definitions:\n" + "\n".join(lines)

    def _summary(self, spec: TransitionSpec) -> str:
        # The task-type prefix is a closed vocabulary in the guide. `reference generation` is
        # "generation guidance ... without serving as a concrete frame"; `video continuation` is
        # "new content continues, extends, resumes, or transitions from an existing source
        # video". A continuing scene is both, and the guide says to join them with " + ".
        kinds = ["reference generation"]
        if spec.continues_previous:
            kinds.append("video continuation")
        who = self._identity_subject(spec) or "the person in this film"
        look = self._look_subject(spec)
        where = f" in {look}" if look else ""
        tail = (
            " The shot carries straight on from <Video 1> with no cut, in the same place, the "
            "same light and the same unbroken moment."
            if spec.continues_previous
            else ""
        )
        return (
            f"summary:\n[{' + '.join(kinds)}] One continuous shot of {who}{where}.{tail}"
        )

    def _retention_analysis(self, spec: TransitionSpec) -> str:
        lines: list[str] = []
        who = self._identity_subject(spec)
        if who:
            lines.append(
                f"{who} (appears in [Shot 1]): fully_preserved - the same face, hair and build, "
                "unchanged and not reinvented."
            )
        pair = self._look_subjects(spec)
        if pair:
            wardrobe, setting = pair
            # `fully_preserved`, NOT `weak_reference`. Craft rule 12 is about the LAYOUT, and
            # weakening the whole reference to express it cost the wardrobe and the room too.
            lines.append(
                f"{wardrobe} (appears in [Shot 1]): fully_preserved - the same garment, the same "
                "colour and cut, the same accessories, unchanged."
            )
            lines.append(
                f"{setting} (appears in [Shot 1]): fully_preserved - the same room with its own "
                "signage, furniture, plants, wall colour, glass and daylight. This is a specific "
                "clinical research office and not a generic corporate one. Only the reference's "
                "flat poster layout is dropped; everything the room is made of is kept."
            )
        if spec.continues_previous:
            lines.append(
                "<Video 1> (continuation source): fully_preserved - the same person, wardrobe, "
                "desk, room, lens and colour grade carry straight over, and the new shot begins "
                "where it ended."
            )
        if not lines:
            return ""
        return "retention_analysis:\n" + "\n".join(lines)

    @staticmethod
    def _assert_clauses(spec: TransitionSpec, answer: dict[str, Any]) -> list[str]:
        """What the prompt actually claims, so QC can join an outcome back to the words that
        caused it. Derived from the same flags `_assemble` reads — a hardcoded list here would
        drift from the prompt the moment a constraint was turned off."""
        clauses: list[str] = []
        if spec.constraints.no_freeze and spec.role is not ClipRole.END_CARD:
            clauses.append("no_freeze")
        if spec.constraints.no_dissolve:
            clauses.append("no_dissolve")
        if spec.constraints.no_text:
            clauses.append("text_integrity")
        if spec.constraints.no_speech:
            clauses.append("no_speech")
        if spec.identity_asset_ids:
            clauses.append("identity_locked")
        if spec.continues_previous:
            clauses.append("continues_previous")
        if answer.get("notes"):
            clauses.append("author_notes_unhonoured")
        return clauses

    def _resolution_for(self, spec: TransitionSpec) -> str:
        """`no_text` is the default for a scripted film, so this normally returns whatever the
        compiler was configured with. A scene that DOES carry text is forced to 2K, because
        Hebrew garbles at 768P and renders correctly at 2K."""
        if not spec.constraints.no_text:
            return MAX_RESOLUTION
        return self.resolution if self.resolution in (MAX_RESOLUTION, DRAFT_RESOLUTION) else (
            MAX_RESOLUTION
        )


#: What the video model is told when a scene continues the one before it. Reference mode cannot
#: pin a frame, so continuity has to be NAMED — and named on the dimensions that actually break
#: between independently generated shots. `h3_reference.CONTINUITY_DIMENSIONS` is the same idea
#: for a reference VIDEO; this is the wording for when there is no video to point at.
SAME_SCENE_AS_BEFORE = (
    "This shot continues the shot immediately before it: the same room, the same desk, the same "
    "day, the same person in the same clothes, the same hour of daylight, the same colour grade "
    "and the same camera height. Nothing is re-lit and nothing is re-set between the two."
)

__all__ = [
    "IDENTITY_LOCK_SUBJECT",
    "RULES",
    "SAME_SCENE_AS_BEFORE",
    "SCENE_SCHEMA",
    "H3ScriptCompiler",
]
