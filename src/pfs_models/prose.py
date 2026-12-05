"""The clause library. Every string in this module earned its place in the reference project.

This file is the reason S5 exists as its own section: the planner emits *structure*
(`occluder.kind = CLOTH`), and the prose that reaches the model is written here and nowhere
else. If a sentence that reaches a model appears outside `pfs_models`, the boundary
(`docs/08 §7 item 2`) has leaked.

Three gates run on our own output, because the compiler is perfectly capable of writing the
sentences that cost the reference project real money:

  * `find_banned_verb(..., allow_negations=True)` (from `pfs_contracts.validation`) —
    fabricated speech. The stem-based list and the negation strip both live in contracts now;
    S5's local widening was folded in there (CCR-M-02, landed).
  * `find_freeze_phrase` — the F1 sentence that caused *every* freeze in the reference film.
  * `find_blend_phrase` — F3/F6: asking light, colour or an assertion of continuity to do a
    transition's work. The model reads all of it as "blend two scenes".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from pfs_contracts.domain.enums import (
    Amplitude,
    BrightnessClass,
    CameraVerb,
    EntryMode,
    OccluderKind,
    Speed,
)
from pfs_contracts.domain.spec import Occluder, PersonAction
from pfs_contracts.domain.values import CameraMove, ConstraintSet, Prop, ResolvedFrameFacts
from pfs_contracts.validation.banned_verbs import find_banned_verb

# --------------------------------------------------------------------------- #
# Gates
# --------------------------------------------------------------------------- #

#: Phrases that instruct the model to *reproduce a still image*. F1: shipped in the shared
#: preamble of clips 05-14 and produced a 2.7s frozen tail on a 6.6s clip (41%). The
#: official FL2VA guide warns against it in the same words: "the body should not repeat two
#: static image descriptions".
FREEZE_PHRASES: tuple[str, ...] = (
    "settles exactly into the composition",
    "settles exactly into",
    "settles into the composition of the final reference image",
    "matches the final reference image exactly",
    "holds on the final composition",
    "comes to a complete stop and holds",
    "freezes on the final frame",
)

#: Phrases that ask for a transition *outcome* instead of supplying a physical mechanism.
#: F3 (a daylight bloom, clip 16) and F6 (an asserted "physically connected" sky, 22/22b)
#: both produced exactly the PowerPoint dissolve the user rejected. "no seam" is a
#: requirement, not an instruction.
BLEND_PHRASES: tuple[str, ...] = (
    "the light brightens into",
    "blooms across the lens",
    "washes the frame pale",
    "the world transforms",
    "the scene is simply different",
    "no seam, no join",
    "physically connected to",
    "dissolves into",
    "cross-fades",
    "fades into the next",
)


_FREEZE = tuple((p, re.compile(re.escape(p), re.IGNORECASE)) for p in FREEZE_PHRASES)
_BLEND = tuple((p, re.compile(re.escape(p), re.IGNORECASE)) for p in BLEND_PHRASES)


def find_freeze_phrase(text: str) -> str | None:
    """Return the first freeze-inducing phrase in `text`, or None."""
    for phrase, pattern in _FREEZE:
        if pattern.search(text):
            return phrase
    return None


def find_blend_phrase(text: str) -> str | None:
    """Return the first blend-inducing phrase in `text`, or None."""
    for phrase, pattern in _BLEND:
        if pattern.search(text):
            return phrase
    return None


class ProseViolation(ValueError):
    """Our own output failed one of the three gates, or a compile was attempted without the
    facts it needs. Raised rather than returned: a prompt that trips a gate must never reach
    a paid endpoint."""


def self_check(prompt: str) -> None:
    """Run every gate on a finished prompt. Called by each compiler before it returns.

    A compiler that writes prose is exactly as capable of writing F1 as a human is, so it
    is checked by the same rules it exists to enforce.
    """
    # `allow_negations=True` is the finished-prompt scan: the clause that forbids speech
    # necessarily contains a speech stem, so scanning strictly would fail on the very
    # sentence that makes the prompt safe. An ACTION is scanned strictly instead (V6), and
    # that asymmetry is deliberate — a planner emitting "nobody speaks" as a person's
    # action is a different bug, not a safe prompt.
    hit = find_banned_verb(prompt, allow_negations=True)
    if hit:
        raise ProseViolation(
            f"compiled prompt contains banned speech verb {hit!r}; motivate the camera with "
            "an eyeline instead ('turns to look off to the right')"
        )
    hit = find_freeze_phrase(prompt)
    if hit:
        raise ProseViolation(
            f"compiled prompt contains freeze phrase {hit!r}; that sentence caused every "
            "freeze in the reference project. Use the landing template instead"
        )
    hit = find_blend_phrase(prompt)
    if hit:
        raise ProseViolation(
            f"compiled prompt contains blend phrase {hit!r}; light, colour and assertions of "
            "continuity are read as a cross-dissolve. Supply a mechanism, not an outcome"
        )


# --------------------------------------------------------------------------- #
# Boilerplate (playbook G10) — each clause fixes one named failure
# --------------------------------------------------------------------------- #

NO_SPEECH = "Nobody speaks and no mouth forms words."
NO_FREEZE = "There is no static hold at any point and the shot never freezes."
NO_DISSOLVE = (
    "At no point are two different scenes visible at the same time — there is no "
    "cross-dissolve, no fade, and no ghosting or double exposure."
)
NO_TEXT = "No on-screen text and no subtitles."
NO_AUTONOMOUS_MOTION = "Objects are only ever moved by hand; nothing moves on its own."
NO_LOOKING_AT_LENS = "Nobody looks at the lens."
NO_SPEECH_AUDIO = "No speech and no dialogue at any point."

#: `AmbienceKind` -> the `overall_soundscape:` sentence. **This table is why the enum exists.**
#:
#: The planner chooses WHICH ambience (a production hall does not sound like a restaurant, and it
#: is a creative decision a human should be able to review at Gate B); the compiler decides how it
#: is worded, exactly like the occluder. Before this existed the planner emitted `soundscape=""`
#: to hold the boundary, and the compiler had nothing to render — so every prompt went out with no
#: ambience line at all, while all 23 shipped reference prompts carried one.
#:
#: Wordings are taken from those prompts rather than invented.
AMBIENCE_SENTENCES: dict[str, str] = {
    "party_indoor": "warm indoor party ambience, cups being set down and overlapping chatter",
    "dining": "a busy restaurant interior, cutlery and glasses under low conversation",
    "kitchen_counter": "counter conversation with a fryer hissing somewhere behind it",
    # Deliberately generic: this kind means *room tone*, and `office` is the commonest setting in
    # the corpus, so the original wording ("the echoing tiled acoustic of a crowded entrance
    # hall") was a specific prompt's hall being applied to most clips in the film.
    "hall_room_tone": "the room tone of a busy interior, muffled conversation and footsteps",
    "break_room": "break-room conversation and the rustle of cardboard",
    "industrial_yard": "wind moving across concrete and the hum of a distant compressor",
    "outdoor_nature": "wind through long grass, leaves stirring, birds further off",
    "open_road": "running-shoe footfalls striking asphalt in the open air",
    "sky_air": "a high, clean, airy wind with a soft warm shimmer under it",
}


def ambience_sentence(kind: object, fallback: str = "") -> str:
    """Render the ambience, preferring the structured kind over any free text.

    `fallback` is the legacy free-text `soundscape` field. It is honoured so a caller that still
    sets it keeps working, but the structured form wins: a compiler reading prose it did not write
    is the boundary leaking in the other direction.
    """
    if kind is not None:
        rendered = AMBIENCE_SENTENCES.get(str(kind))
        if rendered:
            return rendered
    return fallback.strip().rstrip(".")

#: The tail of the occluder sentence, and the single highest-value string in the project.
#: Coverage and stillness are INDEPENDENT axes — F2 collapsed them into one clause
#: ("nothing goes fully black and holds"), removed the only mechanism the model had for
#: hiding a change, and produced two cross-dissolves.
OCCLUDER_COVERAGE = (
    "completely fills the entire frame with no background visible at all, still moving and "
    "never holding still for a moment"
)

#: G3's reusable sentence: the change is scheduled *inside* the occlusion window.
CHANGE_WHILE_TEMPLATE = "The change happens entirely while {occluder} fills the lens."

#: A dark occluder that fills the frame *is* darkness — 16b measured 0.67s of fully black.
#: The mitigation is the clause that made 16b shippable at all: the next scene is already
#: in view as the edge clears.
DARK_OCCLUDER_MITIGATION = (
    "As it clears away the new scene is already in view, and the frame never rests on solid "
    "black."
)

#: The landing template. Replaces F1. Note "narrow into ... while everyone stays in motion":
#: the arrival is described as ONGOING, never as an arrival that completes.
LANDING_TEMPLATE = (
    "As the camera comes to rest the framing, faces, clothing and light narrow into the "
    "composition of Picture 2 while everyone stays in motion — {items}."
)

#: END_CARD only. A frozen final second is CORRECT on an end card (AC-G-05), so the
#: no-freeze clause is suppressed and the landing locks instead. G4's phrasing, which
#: measured pixel-stationary for 3.1s with a landing diff of 0.79.
#: The landing for a clip with nobody in it. 22c — the clip the user called "perfect" — has
#: no people at all, and its tail is kept alive by the environment instead: "the cumulus keeps
#: drifting slowly and the halo keeps shimmering, so the shot is still alive and moving at the
#: very last frame". The requirement is unchanged; only the subject of the motion differs.
LANDING_NO_PEOPLE = (
    "The camera eases gently to rest in the framing, scale, light and colour of Picture 2 "
    "while the scene keeps moving, so the shot is still alive and moving at the very last "
    "frame."
)

END_CARD_LANDING = (
    "The framing comes to rest precisely at the position and size it holds in Picture 2. "
    "From that moment the composition is completely locked: it does not move, does not "
    "drift, does not rotate and does not change size again for the rest of the shot."
)

TEXT_INTEGRITY = (
    "The lettering is never distorted, warped, duplicated, misspelled or animated once "
    "revealed."
)

#: Policy-derived bans. `content_bans` are tenant strings (`PolicyPack.content_bans`), so
#: the mapping lives here — the prose for a ban is prose.
CONTENT_BAN_CLAUSES: dict[str, str] = {
    "non_kosher_food": (
        "No meat and no cheese appear together and no non-kosher food is shown; any closed "
        "food container stays shut throughout and its contents are never visible."
    ),
    "competitor_brands": "No competitor branding, logos or packaging appears anywhere in frame.",
    "alcohol": "No alcohol, wine glasses or bottles of alcohol appear in frame.",
}

#: Brand-product handling. The reference user's rule, stated positively: a product is
#: poured, raised, presented — never dropped, slammed, crushed or wasted.
PRODUCT_HANDLING = (
    "held carefully and with pride, level and steady, and nothing is spilled or dropped"
)


# --------------------------------------------------------------------------- #
# Camera prose
# --------------------------------------------------------------------------- #

_VERB_PHRASE: dict[CameraVerb, str] = {
    CameraVerb.PUSH_IN: "pushes in",
    CameraVerb.PULL_OUT: "pulls out",
    CameraVerb.TRUCK_LEFT: "trucks left",
    CameraVerb.TRUCK_RIGHT: "trucks right",
    CameraVerb.TILT_UP: "tilts up",
    CameraVerb.TILT_DOWN: "tilts down",
    CameraVerb.PEDESTAL_UP: "pedestals up",
    CameraVerb.PEDESTAL_DOWN: "pedestals down",
    CameraVerb.ARC: "arcs {direction}",
    CameraVerb.TRACKING: "tracks forward",
    CameraVerb.WHIP_PAN: "whips hard to the {direction}",
    CameraVerb.STATIC: "holds steady",
}

#: Amplitude reads as noise on these: a whip pan is defined by its speed, and "a static
#: shot with medium amplitude" is a contradiction.
_NO_AMPLITUDE: frozenset[CameraVerb] = frozenset({CameraVerb.WHIP_PAN, CameraVerb.STATIC})

_SPEED_ADVERB: dict[Speed, str] = {Speed.SLOW: "slowly"}
_SPEED_PHRASE: dict[Speed, str] = {
    Speed.MODERATE: "at moderate speed",
    Speed.FAST: "at high speed",
    Speed.VERY_FAST: "at very high speed",
}

_AMPLITUDE_WORD: dict[Amplitude, str] = {
    Amplitude.SMALL: "small",
    Amplitude.MEDIUM: "medium",
    Amplitude.LARGE: "large",
}

_DIRECTION = re.compile(r"\b(left|right)\b", re.IGNORECASE)


def direction_in(text: str) -> str | None:
    """"left" or "right" if the text names one, else None."""
    found = _DIRECTION.search(text)
    return found.group(1).lower() if found else None


def _direction_of(move: CameraMove) -> str:
    """Direction for the verbs that need one. Taken from the planner's `note` when it says
    so, defaulting to right — a default is required because ARC and WHIP_PAN are
    ungrammatical without one."""
    return direction_in(move.note) or "right"


def move_phrase(move: CameraMove) -> str:
    """One camera move as natural English.

    Never emitted as stacked labels (`docs/02 §7`): "pushes in slowly with small amplitude",
    not "PUSH_IN/SMALL/SLOW".
    """
    phrase = _VERB_PHRASE[move.verb].format(direction=_direction_of(move))
    parts = [phrase]
    adverb = _SPEED_ADVERB.get(move.speed)
    if adverb:
        parts.append(adverb)
    if move.verb not in _NO_AMPLITUDE:
        parts.append(f"with {_AMPLITUDE_WORD[move.amplitude]} amplitude")
    speed_phrase = _SPEED_PHRASE.get(move.speed)
    if speed_phrase:
        parts.append(speed_phrase)
    return " ".join(parts)


def camera_sentence(moves: Sequence[CameraMove], *, motivated_by_eyeline: bool) -> str:
    """The camera clause.

    Moves sharing an `ordinal` happen *together*; different ordinals happen in sequence.
    That distinction is load-bearing — 22c's accepted rise was "pedestals up and tilts
    upward together in one smooth continuous rise that never stops and never reverses",
    and splitting it into two sequential moves is a different (worse) shot.
    """
    if not moves:
        return ""
    groups: list[list[CameraMove]] = []
    for move in sorted(moves, key=lambda m: m.ordinal):
        if groups and groups[-1][0].ordinal == move.ordinal:
            groups[-1].append(move)
        else:
            groups.append([move])

    rendered: list[str] = []
    for group in groups:
        phrases = [move_phrase(m) for m in group]
        if len(phrases) == 1:
            rendered.append(phrases[0])
        else:
            joined = " and ".join(phrases)
            rendered.append(
                f"{joined} together in one smooth continuous move that never stops and "
                "never reverses"
            )

    lead = "Following his look the camera" if motivated_by_eyeline else "The camera"
    if len(rendered) == 1:
        return f"{lead} {rendered[0]}."
    return f"{lead} {rendered[0]}, then " + ", then ".join(rendered[1:]) + "."


_EYELINE = re.compile(
    r"\b(turns? to look|looking off|glances? (?:off|to)|turns? his head to look)\b",
    re.IGNORECASE,
)


def is_eyeline(action: str) -> bool:
    """Does this action motivate a camera move without fabricating speech?

    The collision is real: a whip pan wants motivation and "he calls out to colleagues" is
    the natural phrasing (F10, deleted clip 14c). An eyeline does the same narrative work.
    """
    return bool(_EYELINE.search(action))


# --------------------------------------------------------------------------- #
# Occluder prose — the mechanism, per kind and per entry mode
# --------------------------------------------------------------------------- #

#: How the occluding matter ARRIVES. Keyed by kind; the entry mode chooses between the
#: from-outside-frame form (which is why clip 20's coat worked) and the native form (which
#: is why clip 19's asserted carton did not exist, twice).
_ARRIVAL: dict[OccluderKind, dict[EntryMode, str]] = {
    OccluderKind.CLOTH: {
        EntryMode.FROM_FRAME_EDGE: (
            "A hand reaches in from the {direction} edge of frame holding {object} and shakes "
            "it open with a snap; the fabric billows out toward the lens, rippling and "
            "unfurling, and sweeps across until it"
        ),
        EntryMode.NATIVE_TO_SCENE: (
            "{object} lifts and billows out toward the lens, rippling and unfurling, and "
            "sweeps across until it"
        ),
        EntryMode.CAMERA_TRAVELS_INTO: (
            "The camera travels straight into {object}, which billows up to meet the lens "
            "until it"
        ),
    },
    OccluderKind.LIQUID: {
        EntryMode.NATIVE_TO_SCENE: (
            "{object} releases a smooth clean ribbon of liquid and the camera glides toward "
            "the pour until the liquid floods across the lens and"
        ),
        EntryMode.FROM_FRAME_EDGE: (
            "A hand reaches in from the {direction} edge of frame with {object} and tips it "
            "into a steady pour that floods across the lens until it"
        ),
        EntryMode.CAMERA_TRAVELS_INTO: (
            "The camera glides forward into the pour from {object} until the liquid"
        ),
    },
    OccluderKind.SOLID_OBJECT: {
        EntryMode.FROM_FRAME_EDGE: (
            "{object} sweeps in from the {direction} edge of frame and travels across the "
            "lens, close and fast, until it"
        ),
        EntryMode.NATIVE_TO_SCENE: (
            "{object} swings up close past the lens and travels across it until it"
        ),
        EntryMode.CAMERA_TRAVELS_INTO: (
            "The camera pushes in hard against {object} until its surface"
        ),
    },
    OccluderKind.ARCHITECTURAL_EDGE: {
        EntryMode.NATIVE_TO_SCENE: (
            "The near edge of {object} slides past the lens and across it until it"
        ),
        EntryMode.CAMERA_TRAVELS_INTO: (
            "The camera keeps travelling forward through {object} until its near edge passes "
            "across the lens and"
        ),
        EntryMode.FROM_FRAME_EDGE: (
            "The near edge of {object} slides in from the {direction} of frame across the "
            "lens and"
        ),
    },
    OccluderKind.MOTION_BLUR: {
        EntryMode.NATIVE_TO_SCENE: (
            "The surroundings smear into long unreadable horizontal streaks of motion blur; "
            "the blur"
        ),
        EntryMode.CAMERA_TRAVELS_INTO: (
            "The surroundings smear into long unreadable horizontal streaks of motion blur; "
            "the blur"
        ),
        EntryMode.FROM_FRAME_EDGE: (
            "The surroundings smear into long unreadable horizontal streaks of motion blur; "
            "the blur"
        ),
    },
    OccluderKind.VAPOUR: {
        EntryMode.CAMERA_TRAVELS_INTO: (
            "The camera keeps travelling and rises directly into {object}: it rushes up to "
            "meet the lens, its soft dense vapour spreading across the whole frame, "
            "streaming and tumbling past continuously, until it"
        ),
        EntryMode.NATIVE_TO_SCENE: (
            "{object} rolls up to meet the lens, its soft dense vapour spreading across the "
            "whole frame, streaming and tumbling past continuously, until it"
        ),
        EntryMode.FROM_FRAME_EDGE: (
            "{object} sweeps in from the {direction} edge of frame, its soft dense vapour "
            "spreading across the whole frame, until it"
        ),
    },
}


#: Some occluders are not a nameable object. The change-while sentence needs a singular noun
#: phrase, and "while the smeared field, sky and shade structures fills the lens" is not one.
_CHANGE_WHILE_NOUN: dict[OccluderKind, str] = {
    OccluderKind.MOTION_BLUR: "the motion blur",
}


def occluder_sentences(
    occluder: Occluder,
    *,
    effect_budget_s: float,
    direction: str = "right",
    has_people: bool = True,
) -> list[str]:
    """The occluder clause: arrival, full coverage, no hold, and the change scheduled inside
    the occlusion window.

    Raises for PARTICLE and LIGHT rather than writing prose for them. V1 already rejects
    both at Gate B; a compiler that would happily render them anyway is a second, silent
    path back to the failure (confetti in clip 12, a light bloom in clip 16).
    """
    try:
        arrivals = _ARRIVAL[occluder.kind]
    except KeyError as exc:
        raise ProseViolation(
            f"occluder kind {occluder.kind.value!r} cannot hide a scene change: particles "
            "leave gaps between pieces and light is not matter, so both scenes stay visible"
        ) from exc

    arrival = arrivals[occluder.entry].format(object=occluder.source_object, direction=direction)
    short = _CHANGE_WHILE_NOUN.get(occluder.kind) or _short_object(occluder.source_object)

    sentences = [f"{arrival} {OCCLUDER_COVERAGE}."]
    sentences.append(CHANGE_WHILE_TEMPLATE.format(occluder=short))
    if occluder.brightness_class is BrightnessClass.DARK:
        sentences.append(DARK_OCCLUDER_MITIGATION)
    if effect_budget_s > 0:
        # F9: budget roughly a second of effect and spend the rest on faces. A transition
        # that looks impressive but spends its screen time on a flying object has failed.
        tail = ", and the rest of the shot is on faces" if has_people else ""
        sentences.append(
            f"The occlusion lasts about {_seconds_word(effect_budget_s)} before the new "
            f"scene is fully in view{tail}."
        )
    return sentences


def _seconds_word(seconds: float) -> str:
    if seconds <= 1.0:
        return "one second"
    return f"{seconds:.1f} seconds".replace(".0 ", " ")


def _short_object(source_object: str) -> str:
    """The occluder as a noun phrase for the change-while sentence.

    "the soft opaque white cloth" reads correctly; "a white disposable visitor coat" needs
    its article normalised so the sentence isn't "while a coat fills the lens".
    """
    text = source_object.strip()
    for article in ("a ", "an ", "the "):
        if text.lower().startswith(article):
            return "the " + text[len(article) :]
    return "the " + text


# --------------------------------------------------------------------------- #
# People, props, landing
# --------------------------------------------------------------------------- #


def action_items(actions: Iterable[PersonAction]) -> str:
    """Render actions as a list, group clause LAST.

    Every reference prompt for a crowded photo named a few individuals and then covered the
    remainder with one group clause, so nobody is left without an action to hold ("everyone
    stays in motion — shoulders shifting, one adjusting his hair").
    """
    named = [a for a in actions if not a.covers_group]
    group = [a for a in actions if a.covers_group]
    return ", ".join(f"{a.who} {a.action}" for a in [*named, *group])


def opening_actions_sentence(actions: Sequence[PersonAction]) -> str:
    """The opening beat. Semicolon-separated, because these are simultaneous."""
    if not actions:
        return ""
    return _capitalise("; ".join(f"{a.who} {a.action}" for a in actions)) + "."


def prop_sentence(prop: Prop) -> str:
    """A prop arriving in frame.

    FROM_FRAME_EDGE is not a stylistic choice. In keyframe mode `first_frame` is immutable,
    so describing an object as already present when it is not visibly there contradicts the
    pixels — and the model resolves the contradiction in favour of the pixels. Clip 19 lost
    its milk pour twice this way; clip 20's coat, brought in from the edge, worked.
    """
    handling = f", {PRODUCT_HANDLING}" if prop.is_brand_product else ""
    if prop.entry is EntryMode.FROM_FRAME_EDGE:
        if not prop.carried_by_hand:
            # No carrier invented. A hand holding seven manuals at seven different distances
            # from the lens is unbuildable, and a model handed an unbuildable instruction drops
            # most of it -- unpredictably which half.
            #
            # "come into shot" and NOT "enter the frame from its edges". The edge wording was an
            # assumption smuggled in from `EntryMode`'s own name: it is true of paper thrown up
            # from off-camera, and false of a software window opening on a monitor that is
            # already in the frame. Both are the thing V10 actually cares about -- absent from
            # the immutable first frame, therefore not to be described as already present -- and
            # a prompt that said "opening on the three monitor screens ... enter the frame from
            # its edges" contradicted itself in one sentence. Where it comes from belongs to the
            # description, which the author writes; this clause guarantees only that it was not
            # there before.
            #
            # "and keep moving" rather than a bare arrival: `landing_sentence` keeps PEOPLE in
            # motion at the last frame, and nothing kept the props moving. A swarm that arrives
            # and then stops is the freeze, relocated from the actor to the objects.
            return f"{_capitalise(prop.description)} come into shot and keep moving."
        return (
            f"A hand reaches in from the left edge of frame holding {prop.description}"
            f"{handling}."
        )
    if prop.entry is EntryMode.CAMERA_TRAVELS_INTO:
        return f"The camera travels in toward {prop.description}{handling}."
    return f"{_capitalise(prop.description)} is already in frame{handling}."


def landing_sentence(actions: Sequence[PersonAction]) -> str:
    """The anti-freeze landing.

    The freeze is IDLE TIME: H3 performs the described action, finishes early, and sits on
    the end photo until the clock runs out. So the landing has to describe motion that is
    still happening at the final frame.
    """
    items = action_items(actions)
    if not items:
        return LANDING_NO_PEOPLE
    return LANDING_TEMPLATE.format(items=items)


def constraint_clauses(constraints: ConstraintSet, *, suppress_no_freeze: bool) -> list[str]:
    """Boilerplate, in the order the accepted prompts used it.

    `suppress_no_freeze` exists for END_CARD, where a frozen final second is correct and
    QC suppresses freeze metrics (AC-G-05). Do not "fix" an end card.
    """
    out: list[str] = []
    if constraints.no_freeze and not suppress_no_freeze:
        out.append(NO_FREEZE)
    if constraints.no_dissolve:
        out.append(NO_DISSOLVE)
    if constraints.no_autonomous_object_motion:
        out.append(NO_AUTONOMOUS_MOTION)
    if constraints.no_looking_at_lens:
        out.append(NO_LOOKING_AT_LENS)
    if constraints.no_text:
        out.append(NO_TEXT)
    for ban in constraints.policy_bans:
        clause = CONTENT_BAN_CLAUSES.get(ban)
        if clause:
            out.append(clause)
    return out


# --------------------------------------------------------------------------- #
# On-image text
# --------------------------------------------------------------------------- #

#: A quoted on-image text literal. The lookarounds matter: English possessives use the same
#: character, so a naive `'([^']+)'` pairs the apostrophe in "the runner's shoes" with the next
#: real quote and upper-cases the prose between them. Requiring the opening quote not to
#: follow a letter, and the closing quote not to precede one, excludes possessives.
_QUOTED = re.compile(r"(?<![A-Za-z])'([^'\n]{1,60})'(?![A-Za-z])")
_LATIN = re.compile(r"^[A-Za-z0-9 .,\-]+$")


def caps_latin_quoted(text: str) -> str:
    """Upper-case quoted Latin literals.

    Verified: CAPITALS render, lowercase scrambles. 'DAIRYCO' / '1' / 'REHOVOT' came out
    perfect; a lowercase bib turned into invented digits. Hebrew is left untouched — it
    has no case, and its own requirement is 2K, enforced by the adapter.
    """

    def _up(match: re.Match[str]) -> str:
        inner = match.group(1)
        return f"'{inner.upper()}'" if _LATIN.match(inner) else match.group(0)

    return _QUOTED.sub(_up, text)


def _capitalise(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def join_sentences(sentences: Iterable[str]) -> str:
    return " ".join(s.strip() for s in sentences if s and s.strip())


# --------------------------------------------------------------------------- #
# The resolved opening
# --------------------------------------------------------------------------- #

#: What a frame with nothing nameable in it gets. It claims nothing about the frame — a full
#: occluder covering the lens is a real and correct case, and so is a bare horizon. Saying "one
#: continuous surface" would be inventing a surface; saying nothing at all would leave
#: `prev_clip_ending` empty and re-trip `_require_resolved_opening`, which is the bug this
#: function exists to remove.
NOTHING_NAMEABLE = "no separate person or object to single out"


def resolved_opening_clause(facts: ResolvedFrameFacts) -> str:
    """Render `ResolvedFrameFacts` as the one clause `ClipContext.prev_clip_ending` carries.

    This is fix 2 of `docs/ccr/a-chained-clip-can-never-be-compiled.md`, and it lives here for
    the reason the CCR gives: the field goes verbatim into a prompt, so whoever writes it is
    writing prompt prose, and prose is S5's alone (`docs/08 §7 item 2`). The FACTS come from
    `FrameInspector`; only the WORDS are decided here.

    Three refusals, and each one is a real failure that has happened:

    * **`source` must be the resolved frame.** V11 in prose form. 19b's opening was written from
      the original photo and H3 landed a man holding a wooden plaque that was never in it. If the
      inspector says these facts came from a source photo, there is nothing here worth saying.
    * **The strings are untrusted.** They are a vision provider's output, not ours, and they are
      about to be pasted into a paid prompt. A descriptor reading "man speaking into a
      microphone" would fabricate speech through the one door the compiler's own gates do not
      watch, because `self_check` runs with `allow_negations=True` on the finished prompt. So
      each fact is scanned **strictly**, the way an ACTION is scanned under V6.
    * **A freeze or blend phrase is refused too.** "dissolves into" is an ordinary way to
      describe a frame in English and a transition-killer in a prompt.

    A face that is not visible is said to be not visible. That is not decoration: it is the only
    thing standing between "the woman in the red coat" and a model helpfully supplying her a
    face (`CLAUDE.md` rule 1). The clause describes; it never instructs.
    """
    if facts.source != "resolved_frame":
        raise ProseViolation(
            f"cannot describe an opening from {facts.source!r}: the opening of a chained clip "
            "must come from the previous clip's real extracted last frame, never from the "
            "source photo (V11, CLAUDE.md rule 6)"
        )

    items: list[str] = []
    for person in facts.people:
        _guard_fact(person.descriptor, "person descriptor")
        text = _short_object(person.descriptor)
        # No comma before "whose": the items are joined into a comma list, and a comma here
        # reads as another list item ("...red coat, whose face is not visible, the table").
        items.append(text if person.faces_visible else f"{text} whose face is not visible")
    for obj in facts.objects_visible:
        _guard_fact(obj, "visible object")
        items.append(_short_object(obj))

    return _and_list(items) if items else NOTHING_NAMEABLE


def _guard_fact(text: str, what: str) -> None:
    """Every gate `self_check` runs, but strict, on one untrusted fragment."""
    hit = find_banned_verb(text, allow_negations=False)
    if hit:
        raise ProseViolation(
            f"{what} {text!r} carries the speech stem {hit!r}; a frame description cannot put "
            "fabricated speech into a prompt (CLAUDE.md rule 2)"
        )
    freeze = find_freeze_phrase(text)
    if freeze:
        raise ProseViolation(f"{what} {text!r} carries the freeze phrase {freeze!r}")
    blend = find_blend_phrase(text)
    if blend:
        raise ProseViolation(f"{what} {text!r} carries the blend phrase {blend!r}")


def _and_list(items: Sequence[str]) -> str:
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


__all__ = [
    "AMBIENCE_SENTENCES",
    "BLEND_PHRASES",
    "CHANGE_WHILE_TEMPLATE",
    "CONTENT_BAN_CLAUSES",
    "DARK_OCCLUDER_MITIGATION",
    "END_CARD_LANDING",
    "FREEZE_PHRASES",
    "LANDING_NO_PEOPLE",
    "LANDING_TEMPLATE",
    "NOTHING_NAMEABLE",
    "NO_AUTONOMOUS_MOTION",
    "NO_DISSOLVE",
    "NO_FREEZE",
    "NO_LOOKING_AT_LENS",
    "NO_SPEECH",
    "NO_SPEECH_AUDIO",
    "NO_TEXT",
    "OCCLUDER_COVERAGE",
    "PRODUCT_HANDLING",
    "TEXT_INTEGRITY",
    "ProseViolation",
    "action_items",
    "ambience_sentence",
    "camera_sentence",
    "caps_latin_quoted",
    "constraint_clauses",
    "direction_in",
    "find_blend_phrase",
    "find_freeze_phrase",
    "is_eyeline",
    "join_sentences",
    "landing_sentence",
    "move_phrase",
    "occluder_sentences",
    "opening_actions_sentence",
    "prop_sentence",
    "resolved_opening_clause",
    "self_check",
]
