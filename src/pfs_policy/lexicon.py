"""Phrase matching for policy rules.

Everything the engine decides comes down to "does this text or label set contain one of
these phrases". Kept in one place so curation, prompt-side checks and output verification
match identically — a ban that fires on a prompt but not on a frame is the cheeseburger
failure again (`docs/05 §3`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize_text(text: str) -> str:
    """Lowercase, punctuation to single spaces, padded so phrase matching is word-exact."""
    return f" {_NON_WORD.sub(' ', text.lower()).strip()} "


def normalize_phrase(phrase: str) -> str:
    return _NON_WORD.sub(" ", phrase.lower()).strip()


def find_phrase(text: str, phrases: Iterable[str]) -> str | None:
    """First phrase present in `text` as whole words, or None.

    Word-exact on purpose, mirroring `banned_verbs.find_banned_verb`: "pork" must not fire
    on "porkless" and "ham" must not fire on "hamper".
    """
    haystack = normalize_text(text)
    for phrase in phrases:
        needle = normalize_phrase(phrase)
        if needle and f" {needle} " in haystack:
            return phrase
    return None


def find_phrase_in_any(texts: Iterable[str], phrases: Iterable[str]) -> tuple[str, str] | None:
    """First `(phrase, text)` hit across several texts — labels plus a caption, typically."""
    phrase_list = list(phrases)
    for text in texts:
        hit = find_phrase(text, phrase_list)
        if hit is not None:
            return hit, text
    return None


def find_combination(
    texts: Iterable[str], groups: Sequence[Sequence[str]]
) -> tuple[str, ...] | None:
    """Return one phrase per group when *every* group is represented, else None.

    This is how "meat and dairy in the same frame" is expressed: neither beef nor cheese is
    banned alone, and a cheeseburger is both. The texts are searched as one pool because the
    ban is about co-occurrence in a frame, not within a single label.
    """
    pool = list(texts)
    hits: list[str] = []
    for group in groups:
        hit = find_phrase_in_any(pool, group)
        if hit is None:
            return None
        hits.append(hit[0])
    return tuple(hits)
