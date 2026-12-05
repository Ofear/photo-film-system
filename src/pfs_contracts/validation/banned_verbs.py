"""The banned-verb list (V6) and its sanctioned replacements.

Never make a real person appear to speak. Putting invented words in a colleague's mouth is
fabrication in the same class as inventing a face — and colleagues recognise each other.
This is a platform invariant, not a tenant preference.
"""

from __future__ import annotations

import re

#: Speech STEMS, matched with their inflections. Stems rather than an enumeration of forms
#: because the enumerated list was one inflection away from a hole in every entry: it held
#: "answers"/"answering" but not the bare infinitive after "turns to", so
#:
#:     "a woman turns to answer someone behind her"
#:
#: passed the gate. That line is not hypothetical and not from a rejected clip -- it is in
#: the prompt for clip 11b, which SHIPPED in the reference film (3 references in
#: Dairyco-2026.kdenlive), and the same prompt ends "while everyone keeps talking and
#: moving". Both fabricate speech; both got through because nothing was checking. Found by
#: S5, docs/ccr/models-missing-leaf-types.md CCR-M-02.
SPEECH_STEMS: tuple[str, ...] = (
    "speak",
    "say",
    "said",
    "shout",
    "answer",
    "reply",
    "replie",
    "explain",
    "ask",
    "chat",
    "talk",
    "whisper",
    "mouth",
    "murmur",
    "mutter",
    "yell",
    "exclaim",
    "converse",
)

#: Multi-word and non-stemmable phrases.
BANNED_PHRASES: tuple[str, ...] = (
    "calls out",
    "calling out",
    "call out to",
    "mid-sentence",
    "mid sentence",
    "mid-conversation",
    "mid conversation",
    "in conversation with",
)

#: Kept as the public name every section already imports. Now derived, so a stem and its
#: inflections can never drift apart.
BANNED_VERBS: tuple[str, ...] = SPEECH_STEMS + BANNED_PHRASES

#: Clauses that FORBID speech necessarily contain a speech stem: "Nobody speaks and no mouth
#: forms words" contains "speaks". Scanning a finished prompt therefore fails on the very
#: sentence that makes it safe. This lives beside the verb list rather than in one consumer
#: because S5, S7 and S11 all scan finished prose and all hit it.
SANCTIONED_NEGATIONS: tuple[str, ...] = (
    "nobody speaks and no mouth forms words",
    "neither of them speaks and no mouth moves",
    "nobody speaks and no mouth moves",
    "nobody speaks",
    "no one speaks",
    "nobody is speaking",
    "neither of them speaks",
    "neither of them is speaking",
    "neither speaks",
    "no mouth forms words",
    "no mouths form words",
    "no mouth moves",
    "no mouths move",
    "no mouth opens",
    "nobody talks",
    "no speech",
    "without speaking",
    "does not speak",
    "do not speak",
    "never speaks",
)


def strip_sanctioned_negations(text: str) -> str:
    """Remove the no-speech instructions before scanning for fabricated speech.

    Order matters: longest first, so "nobody speaks and no mouth forms words" is removed
    whole rather than leaving "and no mouth forms words" behind.
    """
    out = text
    for phrase in sorted(SANCTIONED_NEGATIONS, key=len, reverse=True):
        out = re.sub(re.escape(phrase), " ", out, flags=re.IGNORECASE)
    return out


#: Non-verbal alternatives that keep people alive. These carry the same energy without the
#: fabrication, and produced the first zero-freeze clips in the reference project.
ALLOWED_ACTIONS: tuple[str, ...] = (
    "laughing",
    "clinking",
    "reaching",
    "turning to look",
    "nodding",
    "raising",
    "setting down",
    "eating",
    "shifting weight",
    "patting a shoulder",
    "grinning",
    "leaning in",
    "tipping his head back",
    "adjusting",
    "rocking on his heels",
)

#: A stem matches its own inflections (answer, answers, answering, answered) but must still
#: respect the LEFT word boundary, so "walks" never trips on "talk" and "restalks" never
#: trips on "talk".
_PATTERNS = tuple(
    (stem, re.compile(rf"\b{re.escape(stem)}(?:s|es|ed|ing)?\b", re.IGNORECASE))
    for stem in SPEECH_STEMS
) + tuple(
    (phrase, re.compile(rf"\b{re.escape(phrase)}", re.IGNORECASE)) for phrase in BANNED_PHRASES
)


def find_banned_verb(text: str, *, allow_negations: bool = False) -> str | None:
    """Return the first banned phrase found, or None.

    Word-boundary matching is deliberate: "talks" must match but "walks" must not, and
    "he stalks" must not trip on "talks".

    Pass `allow_negations=True` when scanning a FINISHED PROMPT rather than a single action,
    so the no-speech instruction that makes the prompt safe is not itself reported as a
    violation. Actions (V6 at Gate B) must be scanned with the default.
    """
    haystack = strip_sanctioned_negations(text) if allow_negations else text
    for verb, pattern in _PATTERNS:
        if pattern.search(haystack):
            return verb
    return None


def suggest_replacement(text: str) -> str:
    """A usable hint for the repair ladder.

    A whip pan legitimately needs motivation, and "he calls out to colleagues" is the
    natural phrasing — so the sanctioned substitute is an EYELINE, which does the same
    narrative work with no fabricated speech.
    """
    hit = find_banned_verb(text)
    if not hit:
        return text
    return (
        f"replace {hit!r} with a non-verbal action — e.g. 'turns to look off to the right' "
        "to motivate a camera move, or 'laughs', 'nods', 'raises his cup'"
    )
