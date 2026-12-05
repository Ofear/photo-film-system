"""Keeping fabricated speech out of the text this section hands downstream.

**This is not a duplicate of V6.** V6 scans `PersonAction.action`, which S4 draws from a
closed non-verbal vocabulary and therefore cannot fail. The text that *can* fail is the text
S4 copies **verbatim out of `PhotoFacts`**, i.e. out of this section:

  * `PersonAction.who` ← `PhotoFacts.people[].descriptor` — `pfs_planning/actions.py:137`,
    emitted into the prompt as `f"{a.who} {a.action}"` (`pfs_models/prose.py:507`)
  * `Occluder.source_object` ← `PhotoFacts.objects` — `pfs_planning/planner.py:187`,
    formatted straight into the occluder sentence (`pfs_models/prose.py:456`)

So a VLM that answers `descriptor: "woman answering the phone"` puts a speech verb in the
model's prompt, unchecked by every rule between here and the API. That is the same hole
`SPEECH_STEMS` was rewritten to close, arriving from the other side — and it comes from a
vision model's word choice, which no amount of prompt discipline downstream can constrain.

Two rules, and the split is the point:

  1. **The stored row is never altered.** `asset_analysis` records what the VLM said; a
     normalizer that quietly edited descriptions would make the ledger a work of fiction.
     Hits are recorded in `PhotoAnalysis.speech_flags` instead.
  2. **The prompt-bound projection is trimmed.** `to_photo_facts()` cuts each descriptor,
     caption and object at the speech verb and keeps the leading visual part —
     "man in grey t-shirt talking to a colleague" → "man in grey t-shirt", which is what the
     compiler wanted anyway. The same projection caps length to V12's word limits, since a
     descriptor is the other thing S4 emits without authoring: a wordy VLM would make the
     planner fail a rule about prose it never wrote.

Trimming rather than substituting is deliberate: `suggest_replacement` returns a repair
*hint* for a human, not a rewritten phrase, and splicing "laughing" into someone's
description invents a fact about a real person. Cutting only ever removes a claim.
"""

from __future__ import annotations

import re

from pfs_contracts.validation.banned_verbs import find_banned_verb
from pfs_contracts.validation.rules import MAX_DESCRIPTOR_WORDS

#: Dangling words left behind by a cut, removed so the trimmed text reads as a noun phrase:
#: "man in grey t-shirt who" → "man in grey t-shirt". Pronouns are included because a
#: trailing subject pronoun is always the head of the clause that was just removed
#: ("woman in yellow dress, and she asks" → "woman in yellow dress").
_DANGLING = frozenset(
    {
        "a", "an", "and", "as", "at", "before", "but", "for", "from", "he", "her", "him",
        "his", "i", "in", "into", "it", "its", "of", "on", "or", "she", "that", "the",
        "their", "them", "then", "they", "to", "we", "which", "while", "who", "whom",
        "with", "without", "you",
    }
)

#: Applied in order when a trim makes two people's descriptors collide. Distinctness is
#: load-bearing: V4 counts DISTINCT descriptors and V8 compares descriptor sets, so a
#: collision would under-count visible people and switch off the anti-freeze rule.
_DEDUPE_PREFIXES = ("another ", "a third ", "a fourth ", "a fifth ")

#: Last resort when a descriptor is nothing but speech ("whispering to someone").
FALLBACK_DESCRIPTOR = "a person in frame"


def speech_hit(text: str) -> str | None:
    """The first speech stem or phrase in `text`, or None.

    Scanned strictly (`allow_negations=False`): these are fragments, never finished prompts,
    so a sanctioned no-speech clause cannot legitimately appear in one.
    """
    return find_banned_verb(text)


def speech_free(text: str) -> str:
    """`text` cut at its first speech verb, keeping the leading visual part.

    Returns `""` when nothing survives — the caller decides what to substitute, because a
    descriptor needs a distinct fallback and an object simply drops out.
    """
    hit = speech_hit(text)
    if hit is None:
        return text.strip()
    match = re.search(rf"\b{re.escape(hit)}", text, re.IGNORECASE)
    head = text[: match.start()] if match else ""
    words = head.replace(",", " ").split()
    while words and words[-1].lower().strip(".,;:") in _DANGLING:
        words.pop()
    return " ".join(words).strip(" .,;:")


def cap_words(text: str, limit: int = MAX_DESCRIPTOR_WORDS) -> str:
    """First `limit` words, keeping the head.

    V12 caps `PersonAction.who` and `Occluder.source_object` at 8 words as the only available
    symptom of "S4 started writing prose". S4 does not write them — it copies them from here —
    so a verbose VLM ("man in the grey basketball t-shirt by the second tank") would raise a
    prose violation against the planner for wording the planner never chose. Capped at the
    boundary instead, head-first because discriminating attributes come early.
    """
    words = text.split()
    if len(words) <= limit:
        return text.strip()
    return " ".join(words[:limit]).strip(" .,;:")


def prompt_safe_descriptors(descriptors: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Speech-trimmed, V12-capped, distinct, non-empty — in that order."""
    out: list[str] = []
    taken: set[str] = set()
    for descriptor in descriptors:
        candidate = cap_words(speech_free(descriptor)) or FALLBACK_DESCRIPTOR
        if candidate in taken:
            for prefix in _DEDUPE_PREFIXES:
                if (prefixed := prefix + candidate) not in taken:
                    candidate = prefixed
                    break
            else:
                candidate = f"{candidate} ({len(out) + 1})"
        taken.add(candidate)
        out.append(candidate)
    return tuple(out)


def prompt_safe_objects(objects: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Speech-trimmed and V12-capped, dropping anything that was nothing but speech.

    Dropping is safe here and would not be for a person: an object that survives only as a
    speech verb ("answering machine" → "") is one S4 must not choose as an occluder, and
    absence is exactly how it declines to.
    """
    return tuple(trimmed for obj in objects if (trimmed := cap_words(speech_free(obj))))


def scan(fields: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    """`("field:verb", ...)` for every field whose text contains a speech verb.

    Recorded on the analysis rather than raised: a VLM's word choice is not a pipeline
    error, and the flag is what makes "the compiler said X because analysis said Y"
    reconstructable from the ledger.
    """
    flags: list[str] = []
    for name, texts in sorted(fields.items()):
        for text in texts:
            hit = speech_hit(text)
            if hit:
                flags.append(f"{name}:{hit}")
    return tuple(flags)
