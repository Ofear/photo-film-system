"""Structured people-actions (V4) and action phases (V5).

`PersonAction.action` and `ActionPhase.description` are typed `str` in the contract, which is
the one place the S4/S5 boundary could leak. It does not leak here: this module emits only

  * `who` — a descriptor copied verbatim from `PhotoFacts`, i.e. analysis output, or the
    single token `everyone` for the group clause, and
  * `action` / `description` — a value drawn from a closed vocabulary (`ActionVerb`,
    `PhaseKind`) whose members come from the contract's own sanctioned list.

No sentence is composed. S5 expands `nodding` into whatever its dialect wants; the planner
never decides the wording, only which non-verbal beat is happening.

Why V4's shape is what it is: every reference prompt for a crowded photo named a few
individuals and then covered the remainder with one group clause. Beyond three names,
adherence degrades and the extra names buy nothing — but anyone left with no action to hold
freezes, which is what clips 13 and 14 did.
"""

from __future__ import annotations

from enum import StrEnum

from pfs_contracts.domain import ActionPhase, PersonAction, PhotoFacts
from pfs_contracts.validation import find_banned_verb
from pfs_contracts.validation.rules import MAX_DESCRIPTOR_WORDS, MAX_NAMED_ACTIONS

#: The `who` of the group clause. One token, not a phrase.
GROUP_WHO = "everyone"


class ActionVerb(StrEnum):
    """Closed vocabulary, every member taken from `validation.banned_verbs.ALLOWED_ACTIONS`.

    Nothing here can trip V6, and a test asserts that against `find_banned_verb` rather than
    trusting the list — the point of V6 is that a plausible-sounding action ("he calls out to
    the others") is exactly what a writer reaches for.
    """

    LAUGHING = "laughing"
    NODDING = "nodding"
    RAISING = "raising"
    REACHING = "reaching"
    TURNING_TO_LOOK = "turning to look"
    CLINKING = "clinking"
    SHIFTING_WEIGHT = "shifting weight"
    PATTING_A_SHOULDER = "patting a shoulder"
    LEANING_IN = "leaning in"
    GRINNING = "grinning"


#: Rotation order. `TURNING_TO_LOOK` leads because it is the sanctioned motivation for a
#: camera move: an eyeline does the narrative work that fabricated speech was reached for.
VERB_ROTATION: tuple[ActionVerb, ...] = (
    ActionVerb.TURNING_TO_LOOK,
    ActionVerb.LAUGHING,
    ActionVerb.RAISING,
    ActionVerb.NODDING,
    ActionVerb.REACHING,
    ActionVerb.CLINKING,
    ActionVerb.LEANING_IN,
    ActionVerb.GRINNING,
    ActionVerb.PATTING_A_SHOULDER,
    ActionVerb.SHIFTING_WEIGHT,
)

#: What the group does collectively. Never an individual gesture — "everyone patting a
#: shoulder" is nonsense, and a nonsense clause is a clause the model drops.
GROUP_VERB_ROTATION: tuple[ActionVerb, ...] = (
    ActionVerb.SHIFTING_WEIGHT,
    ActionVerb.LAUGHING,
    ActionVerb.LEANING_IN,
    ActionVerb.GRINNING,
)


class PhaseKind(StrEnum):
    """A distinct beat of motion. Named by function, so S5 can phrase each one."""

    ESTABLISH = "establish"
    BUILD = "build"
    OCCLUDE = "occlude"
    REVEAL = "reveal"
    LAND = "land"


#: With an occluder the shot has four functional beats; a hard cut has three. Both satisfy
#: V5's `len(phases) >= 3`, and the weights below always sum to 1.0 so the phases fill the
#: whole runtime — the freeze is idle time, so an unaccounted second is a frozen second.
OCCLUDED_PHASES: tuple[tuple[PhaseKind, float], ...] = (
    (PhaseKind.ESTABLISH, 0.25),
    (PhaseKind.OCCLUDE, 0.30),
    (PhaseKind.REVEAL, 0.25),
    (PhaseKind.LAND, 0.20),
)
CUT_PHASES: tuple[tuple[PhaseKind, float], ...] = (
    (PhaseKind.ESTABLISH, 0.35),
    (PhaseKind.BUILD, 0.35),
    (PhaseKind.LAND, 0.30),
)


def distinct_people(from_facts: PhotoFacts, to_facts: PhotoFacts) -> tuple[str, ...]:
    """Distinct visible-face descriptors across both photos, deterministically ordered.

    Distinct, because V4 counts distinct descriptors — summing both photos double-counts
    anyone appearing in each, which is the common case for a transition inside one location.
    Only faces-visible people count: an unrecognisable back of a head does not freeze.
    """
    seen: list[str] = []
    for facts in (from_facts, to_facts):
        for person in facts.visible_people:
            if person.descriptor not in seen:
                seen.append(person.descriptor)
    return tuple(seen)


def partition_descriptors(
    from_facts: PhotoFacts, to_facts: PhotoFacts
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split the visible people into (safe to name, unsafe to name).

    A descriptor is unsafe when it carries a banned verb or runs to sentence length. Both come
    out of the vision model's word choice, not out of planning: S3 found
    `who="woman answering the phone"` passing the old V6 with a sanctioned action and still
    compiling to fabricated speech, and V6 now scans `who` for exactly that. V12 caps the
    length for the same reason — the descriptor is copied verbatim into the prompt.

    The planner cannot rewrite a descriptor (it would be authoring, and it would no longer
    describe anyone real), so it names the safe ones and lets the group clause carry the rest.
    """
    safe: list[str] = []
    unsafe: list[str] = []
    for descriptor in distinct_people(from_facts, to_facts):
        target = (
            unsafe
            if find_banned_verb(descriptor) is not None
            or len(descriptor.split()) > MAX_DESCRIPTOR_WORDS
            else safe
        )
        target.append(descriptor)
    return tuple(safe), tuple(unsafe)


def build_people_actions(
    from_facts: PhotoFacts,
    to_facts: PhotoFacts,
    *,
    rotation_offset: int = 0,
) -> tuple[PersonAction, ...]:
    """Named continuing actions plus a group clause when needed (V4).

    `rotation_offset` (the clip ordinal) walks the vocabulary so consecutive clips do not
    all open on the same gesture. It is deterministic — the same plan always produces the
    same actions, which is what makes a plan diffable across re-runs.
    """
    everyone = distinct_people(from_facts, to_facts)
    if not everyone:
        return ()
    people, unsafe = partition_descriptors(from_facts, to_facts)

    actions: list[PersonAction] = []
    for i, descriptor in enumerate(people[:MAX_NAMED_ACTIONS]):
        verb = VERB_ROTATION[(rotation_offset + i) % len(VERB_ROTATION)]
        actions.append(
            PersonAction(who=descriptor, action=verb.value, continues_to_end=True)
        )

    # The group clause also covers anyone dropped as unsafe to name, so nobody is left without
    # an action to hold — that is what froze clips 13 and 14.
    if len(everyone) > MAX_NAMED_ACTIONS or unsafe:
        group_verb = GROUP_VERB_ROTATION[rotation_offset % len(GROUP_VERB_ROTATION)]
        actions.append(
            PersonAction(
                who=GROUP_WHO,
                action=group_verb.value,
                continues_to_end=True,
                covers_group=True,
            )
        )

    return tuple(actions)


def build_phases(duration_s: int, *, has_occluder: bool) -> tuple[ActionPhase, ...]:
    """Phases that account for every second of `duration_s` (V5).

    The last phase absorbs the rounding remainder so the sum is *exactly* `duration_s` — V5
    fails on `total_phase_seconds < duration_s`, and three phases of 1.6666s would round to
    4.99 and fail by a hundredth.
    """
    if duration_s <= 0:
        raise ValueError(f"duration_s must be positive, got {duration_s}")

    weights = OCCLUDED_PHASES if has_occluder else CUT_PHASES
    phases: list[ActionPhase] = []
    allocated = 0.0
    for kind, weight in weights[:-1]:
        seconds = round(duration_s * weight, 2)
        phases.append(ActionPhase(description=kind.value, approx_seconds=seconds))
        allocated += seconds

    last_kind = weights[-1][0]
    remainder = round(duration_s - allocated, 2)
    if remainder <= 0:
        # Only reachable for a duration so short the leading phases consumed it; give the
        # landing a real beat rather than an ActionPhase the contract would reject.
        remainder = 0.1
    phases.append(ActionPhase(description=last_kind.value, approx_seconds=remainder))
    return tuple(phases)
