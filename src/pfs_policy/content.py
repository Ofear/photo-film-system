"""Content checks shared by the prompt side and the output side.

`docs/05 §3`: the cheeseburger was never requested — the prompt said "burger box" and the
model rendered the contents. Prompt-side constraints are necessary and insufficient, so the
same lexicons must run against sampled frames. Sharing the matcher is how they stay the
same check rather than two checks that drift.
"""

from __future__ import annotations

from collections.abc import Sequence

from pfs_contracts.domain.enums import Severity

from .invariants import RULE_NEVER_DEGRADE
from .lexicon import find_combination, find_phrase_in_any
from .packs import PolicyPackSpec
from .verdicts import PolicyFlag

RULE_CONTENT_BAN = "PACK-CONTENT-BAN"
RULE_PRODUCT_HANDLING = "PACK-PRODUCT-HANDLING"

#: Never a tenant setting. Rule: never depict a real person in a degrading, mocking, sexual
#: or violent context (`docs/05 §1`).
DEGRADING_PHRASES: tuple[str, ...] = (
    "mocking",
    "mocked",
    "mocks",
    "ridiculed",
    "ridiculing",
    "humiliated",
    "humiliating",
    "made fun of",
    "laughed at",
    "comically stumbles",
    "trips over",
    "falls flat",
    "slapped",
    "slaps",
    "punched",
    "punches",
    "kicked",
    "strangled",
    "bleeding",
    "undressed",
    "naked",
    "nude",
    "topless",
    "seductive",
    "sexualised",
    "sexualized",
)


def content_ban_flags(
    pack: PolicyPackSpec, texts: Sequence[str], *, subject_id: str
) -> tuple[PolicyFlag, ...]:
    """Flags for every content ban the texts trip, phrase or combination."""
    flags: list[PolicyFlag] = []
    for ban in pack.bans:
        evidence = _ban_evidence(ban.phrases, ban.combinations, texts)
        if evidence is not None:
            flags.append(
                PolicyFlag(
                    rule_id=f"{RULE_CONTENT_BAN}:{ban.id}",
                    subject_id=subject_id,
                    reason=f"content ban {ban.id}: {ban.reason}",
                    evidence=evidence,
                    severity=Severity.BLOCKING,
                )
            )
    return tuple(flags)


def _ban_evidence(
    phrases: Sequence[str], combinations: Sequence[Sequence[str]], texts: Sequence[str]
) -> str | None:
    hit = find_phrase_in_any(texts, phrases)
    if hit is not None:
        phrase, text = hit
        return f"matched {phrase!r} in {text!r}"
    if combinations:
        combo = find_combination(texts, combinations)
        if combo is not None:
            return "co-occurrence of " + " + ".join(repr(c) for c in combo)
    return None


def product_handling_flags(
    pack: PolicyPackSpec, texts: Sequence[str], *, subject_id: str
) -> tuple[PolicyFlag, ...]:
    """Flags for forbidden product handling. Never dropped, crushed, slammed or wasted."""
    flags: list[PolicyFlag] = []
    for rule in pack.product_handling.forbid:
        hit = find_phrase_in_any(texts, rule.match_forms)
        if hit is None:
            continue
        phrase, text = hit
        required = ", ".join(pack.product_handling.require) or "careful handling"
        flags.append(
            PolicyFlag(
                rule_id=f"{RULE_PRODUCT_HANDLING}:{rule.id}",
                subject_id=subject_id,
                reason=(
                    f"the product must never be {rule.id}: {pack.product_handling.reason} "
                    f"Required instead: {required}."
                ),
                evidence=f"matched {phrase!r} in {text!r}",
                severity=Severity.BLOCKING,
            )
        )
    return tuple(flags)


def dignity_flags(texts: Sequence[str], *, subject_id: str) -> tuple[PolicyFlag, ...]:
    """Advisory check: a real person shown degraded, mocked, sexualised or harmed.

    Reported, not refused. Was an unclearable invariant; see `invariants.py` for why that
    reversed. The detection is kept because it is worth knowing before you spend.
    """
    hit = find_phrase_in_any(texts, DEGRADING_PHRASES)
    if hit is None:
        return ()
    phrase, text = hit
    return (
        PolicyFlag(
            rule_id=RULE_NEVER_DEGRADE,
            subject_id=subject_id,
            reason="this would depict a real person degraded, mocked, sexual or harmed",
            evidence=f"matched {phrase!r} in {text!r}",
            severity=Severity.DEGRADING,
            overridable=True,
        ),
    )
