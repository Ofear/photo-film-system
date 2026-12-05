"""De-identification for the Prompt Ledger.

`docs/07 §5`: the ledger is the one place in the system where **indefinite retention meets
personal data**, so it gets the strictest treatment (`docs/05 §4`). Prompts describe real,
identifiable colleagues — *"man in grey basketball t-shirt raises the glass"* — and the row
is kept forever, because that is the asset.

The rule this module implements: **the ledger records the shape of the prompt, never who was
in it.**

Scrubbing has two layers, and the second one exists because the first depends on the caller:

* **Allow-list (exact).** The caller passes the descriptors and names the analysis stage
  actually extracted, so removal is exact rather than a guess at what a name looks like.
* **Undeclared-name heuristic (loud).** Anything capitalised that was *not* declared is
  flagged and **fails the write**. A caller who forgets to populate `Identifiers` gets an
  exception, not a silent leak into the one store kept indefinitely. False positives are
  expected and cheap to resolve — `Identifiers.non_person_terms` exempts them.

Two choices worth stating, because a reviewer will ask:

1. **Placeholders, not deletion.** A person descriptor becomes `<person_1>`, not nothing.
   Deleting it destroys the referential structure — "who does what" — which is exactly what
   the ledger exists to correlate against freeze and dissolve outcomes. Numbering is by
   order of appearance and therefore local to the row: `<person_1>` in two rows means
   nothing in common, so it links no one across projects.
2. **Salted hashes are pseudonyms, not anonymity.** `tenant_hash`/`project_hash` are stable
   HMACs precisely so BI can group by tenant. That is linkage by design; it is why the salt
   is a secret held outside the warehouse, and why the raw ids never travel with the row.

`residual_identifiers` is what enforces both layers: a sweep that returns every finding, which
`assert_deidentified` turns into a refused write. `LedgerWriter` runs it on every row.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Iterable

#: Head nouns that introduce a person. Used to catch descriptors the caller did NOT declare.
_PERSON_NOUNS: Final[tuple[str, ...]] = (
    "man",
    "woman",
    "boy",
    "girl",
    "child",
    "kid",
    "person",
    "guy",
    "lady",
    "gentleman",
    "teenager",
    "worker",
    "employee",
    "colleague",
    "presenter",
    "chef",
)

_COLOURS: Final[tuple[str, ...]] = (
    "white",
    "black",
    "grey",
    "gray",
    "red",
    "blue",
    "green",
    "yellow",
    "orange",
    "purple",
    "pink",
    "brown",
    "beige",
    "navy",
    "cream",
    "striped",
    "checked",
    "floral",
)

_GARMENTS: Final[tuple[str, ...]] = (
    "t-shirt",
    "tshirt",
    "shirt",
    "blouse",
    "hoodie",
    "sweater",
    "jumper",
    "jacket",
    "coat",
    "dress",
    "skirt",
    "trousers",
    "jeans",
    "apron",
    "uniform",
    "overall",
    "overalls",
    "hat",
    "cap",
    "kippah",
    "yarmulke",
    "headscarf",
    "hijab",
    "glasses",
    "badge",
    "lanyard",
)

#: "man in a grey basketball t-shirt" — a person noun followed by a garment description.
#: Bounded to ~60 characters so it cannot run across a clause boundary and swallow the action.
_DESCRIBED_PERSON = re.compile(
    r"\b(?:the\s+|a\s+|an\s+|one\s+)?(?:"
    + "|".join(_PERSON_NOUNS)
    + r")\b(?:\s+(?:in|wearing|with)\s+[^,.;:]{1,60}?\b(?:"
    + "|".join(re.escape(g) for g in _GARMENTS)
    + r")s?)",
    re.IGNORECASE,
)

#: A coloured garment **attached to a person** — "his grey t-shirt", "the woman ... blue apron".
#:
#: The person anchor is essential and not paranoia in reverse: `Occluder.source_object` is
#: routinely a garment ("white visitor coat sweeps across the lens", the reference project's
#: best-performing occluder), and that clause identifies nobody. A residual check that
#: flagged every coloured garment would reject the most valuable prompt knowledge in the
#: system for a privacy gain of zero.
_PERSON_ATTACHED_GARMENT = re.compile(
    r"\b(?:"
    + "|".join((*_PERSON_NOUNS, "his", "her", "their", "he", "she", "they"))
    + r")\b[^.;:!?]{0,40}?\b(?:"
    + "|".join(_COLOURS)
    + r")\b[\w\s-]{0,20}?\b(?:"
    + "|".join(re.escape(g) for g in _GARMENTS)
    + r")s?\b",
    re.IGNORECASE,
)

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE = re.compile(r"(?:(?<=\s)|\A)(?:\+?\d[\d\s-]{7,}\d)(?=\s|\Z|[.,])")
_URL = re.compile(r"https?://\S+")
#: Storage keys and file paths leak tenant/project ids and asset hashes (`docs/03 §2`).
_PATHISH = re.compile(r"\b[\w-]+/[\w./-]{4,}\.(?:png|jpg|jpeg|mp4|json)\b", re.IGNORECASE)


class DeidentConfig(BaseModel):
    """Salt and switches for the de-identification pass.

    The salt is a **secret held outside the warehouse**. In the warehouse, an unsalted
    SHA-256 of a tenant uuid is reversible by anyone who can enumerate tenant uuids — which
    is everyone with read access to operational Postgres.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    salt: str
    hash_length: int = 32

    @field_validator("salt")
    @classmethod
    def _salt_is_long_enough(cls, v: str) -> str:
        if len(v) < 16:
            raise ValueError("de-identification salt must be at least 16 characters")
        return v

    def hash_id(self, value: str) -> str:
        """Stable, salted pseudonym for an internal identifier."""
        digest = hmac.new(self.salt.encode(), value.encode(), hashlib.sha256).hexdigest()
        return digest[: self.hash_length]


#: A capitalised multi-word sequence — "Dana Peretz", "Rosh Hashana", "Ramat HaSharon".
#:
#: This is the belt-and-braces detector, and it exists because the allow-list has one bad
#: failure mode: it is only as complete as the caller. An analysis stage that misses a name,
#: or a compiler that invents one, would otherwise write a real person's name into the single
#: store designed to be kept forever and queried. So an undeclared capitalised n-gram is
#: treated as a *candidate* name and **fails the write**, false positives included: the cost
#: of a false positive is one line added to `non_person_terms`, and the cost of a false
#: negative is PII with indefinite retention. Those are not comparable.
#:
#: Requires a lowercase letter after each capital, so "A", "No" and shouted single words do
#: not match, and caps at three words so it cannot swallow a clause.
_CAPITALISED_NGRAM = re.compile(r"\b[A-Z][a-z]{1,20}(?:\s+(?:[A-Z][a-zA-Z]{1,20})){1,2}\b")

#: Words that begin a sentence and are followed by a capitalised word often enough to be worth
#: excluding up front. Everything else project-specific goes in `Identifiers.non_person_terms`.
_NGRAM_STOPWORDS: Final[frozenset[str]] = frozenset(
    {"the", "a", "an", "no", "and", "then", "as", "her", "his", "their", "one", "two", "he", "she"}
)


class Identifiers(BaseModel):
    """What the caller knows is identifying in this prompt.

    Populated from the analysis stage's `PersonFacts.descriptor` values and any names the
    tenant supplied. Exact strings, so removal is exact — pattern matching alone would keep
    missing the descriptor phrasings a compiler invents.

    The allow-list is the primary mechanism but not the only one: anything capitalised that
    the caller did *not* declare is flagged by `_CAPITALISED_NGRAM` and refused, so a caller
    who forgets to populate this gets an exception instead of a silent leak.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    descriptors: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    extra_terms: tuple[str, ...] = Field(
        default=(),
        description=(
            "Project-specific identifiers that are NOT people: a venue name, badge text, a "
            "team name. Replaced with <term_N>, not <person_N>."
        ),
    )
    non_person_terms: tuple[str, ...] = Field(
        default=(),
        description=(
            "Capitalised phrases known not to be people, exempted from the undeclared-name "
            "heuristic and left in the text verbatim: 'Rosh Hashana', 'New Year', a product "
            "line. Use this to silence a false positive rather than weakening the detector."
        ),
    )

    def person_terms(self) -> tuple[str, ...]:
        """Terms that denote a person. Longest first, so 'man in grey basketball t-shirt' is
        replaced before 'man' — otherwise the short match strands the rest of the descriptor
        and leaves it unmatchable."""
        return _longest_first((*self.descriptors, *self.names))

    def term_terms(self) -> tuple[str, ...]:
        """Non-person identifiers, which get their own placeholder class."""
        return _longest_first(self.extra_terms)

    def all_terms(self) -> tuple[str, ...]:
        """Every declared term, person or not. Used by the residual sweep."""
        return _longest_first((*self.descriptors, *self.names, *self.extra_terms))


def _longest_first(raw: tuple[str, ...]) -> tuple[str, ...]:
    terms = {t.strip() for t in raw if t.strip()}
    return tuple(sorted(terms, key=len, reverse=True))


class DeidentResult(BaseModel):
    """The scrubbed text plus what was done to it, so the pass is auditable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    replacements: int
    person_slots: int
    term_slots: int = 0
    residual: tuple[str, ...] = ()

    @property
    def is_clean(self) -> bool:
        return not self.residual


def deidentify_prompt(
    prompt: str,
    identifiers: Identifiers | None = None,
    *,
    placeholder: str = "person",
    term_placeholder: str = "term",
) -> DeidentResult:
    """Replace people with positional placeholders, then sweep for what survived.

    Order matters twice over:

    * declared terms before the pattern-matched described-person fallback — reversing it lets
      the fallback rewrite half a declared descriptor and leave the rest unmatchable;
    * **people and non-people in separate slot namespaces.** A venue in `extra_terms` becomes
      `<term_1>`, never `<person_3>`. Sharing one counter is harmless for privacy and wrong for
      BI: "distinct people per clip" is a real ledger query, and it would over-count every clip
      shot at a named venue.
    """
    identifiers = identifiers or Identifiers()
    text = prompt
    person_slots: dict[str, str] = {}
    term_slots: dict[str, str] = {}
    replacements = 0

    def slot_for(slots: dict[str, str], prefix: str, term: str) -> str:
        key = term.lower()
        if key not in slots:
            slots[key] = f"<{prefix}_{len(slots) + 1}>"
        return slots[key]

    # Non-person terms first: a venue name can contain a word that also looks like a person
    # descriptor, and claiming it as a place is the more specific statement.
    for group, slots, prefix in (
        (identifiers.term_terms(), term_slots, term_placeholder),
        (identifiers.person_terms(), person_slots, placeholder),
    ):
        for term in group:
            pattern = re.compile(re.escape(term), re.IGNORECASE)
            if pattern.search(text):
                token = slot_for(slots, prefix, term)
                text, count = pattern.subn(token, text)
                replacements += count

    def replace_described(match: re.Match[str]) -> str:
        return slot_for(person_slots, placeholder, match.group(0))

    text, count = _DESCRIBED_PERSON.subn(replace_described, text)
    replacements += count

    for pattern, token in ((_EMAIL, "<email>"), (_URL, "<url>"), (_PATHISH, "<path>")):
        text, count = pattern.subn(token, text)
        replacements += count
    text, count = _PHONE.subn("<phone>", text)
    replacements += count

    return DeidentResult(
        text=text,
        replacements=replacements,
        person_slots=len(person_slots),
        term_slots=len(term_slots),
        residual=residual_identifiers(text, identifiers),
    )


def undeclared_name_candidates(
    text: str, identifiers: Identifiers | None = None
) -> tuple[str, ...]:
    """Capitalised phrases that look like undeclared names.

    Deliberately over-eager. It cannot tell "Dana Peretz" from "Rosh Hashana", and it is not
    supposed to: the caller resolves the ambiguity by declaring one as a name and the other in
    `non_person_terms`, and until they do, the row does not get written.
    """
    identifiers = identifiers or Identifiers()
    exempt = {t.strip().lower() for t in identifiers.non_person_terms if t.strip()}
    found: list[str] = []
    for match in _CAPITALISED_NGRAM.finditer(text):
        phrase = match.group(0)
        lowered = phrase.lower()
        if lowered in exempt or any(lowered in term for term in exempt):
            continue
        # A sentence-initial article followed by a capitalised word is a grammar artefact, not
        # a name: "The Kiddush cup" should flag on "Kiddush", not on "The Kiddush".
        first, _, rest = phrase.partition(" ")
        if first.lower() in _NGRAM_STOPWORDS:
            if not rest:
                continue
            trimmed = undeclared_name_candidates(rest, identifiers)
            found.extend(trimmed)
            continue
        found.append(phrase)
    return tuple(dict.fromkeys(found))


def residual_identifiers(text: str, identifiers: Identifiers | None = None) -> tuple[str, ...]:
    """What still looks identifying. Empty tuple means the text may be retained forever.

    Findings are the *category* plus the offending substring, because a writer that rejects
    a row without saying which clause failed forces the caller to guess.
    """
    identifiers = identifiers or Identifiers()
    found: list[str] = []
    for term in identifiers.all_terms():
        if re.search(re.escape(term), text, re.IGNORECASE):
            found.append(f"declared_term:{term}")
    for label, pattern in (
        ("person_attached_garment", _PERSON_ATTACHED_GARMENT),
        ("email", _EMAIL),
        ("url", _URL),
        ("path", _PATHISH),
        ("phone", _PHONE),
    ):
        for match in pattern.finditer(text):
            found.append(f"{label}:{match.group(0).strip()}")
    for phrase in undeclared_name_candidates(text, identifiers):
        found.append(f"undeclared_name_candidate:{phrase}")
    return tuple(dict.fromkeys(found))


def assert_deidentified(text: str, identifiers: Identifiers | None = None) -> None:
    """Raise unless `text` is safe for indefinite retention."""
    residual = residual_identifiers(text, identifiers)
    if residual:
        raise ValueError(
            "refusing to write an identifiable prompt to the ledger — the ledger is "
            f"retained indefinitely (docs/07 §5). Residual: {list(residual)}"
        )


def generalise_person_count(people: Iterable[object]) -> int:
    """Count, don't describe. `n_people` is a ledger column; the people are not."""
    return sum(1 for _ in people)


def prompt_fingerprint(text: str) -> str:
    """Content hash of the *de-identified* prompt.

    Drift detection (`docs/07 §5.4`) is "same prompt hash, same model, worse metrics over
    time", so the hash must be over the text actually stored — hashing the raw prompt would
    make the column unjoinable to the text beside it, and would also be a hash of personal
    data.
    """
    return hashlib.sha256(text.encode()).hexdigest()[:32]


__all__ = [
    "DeidentConfig",
    "DeidentResult",
    "Identifiers",
    "assert_deidentified",
    "deidentify_prompt",
    "generalise_person_count",
    "prompt_fingerprint",
    "residual_identifiers",
    "undeclared_name_candidates",
]
