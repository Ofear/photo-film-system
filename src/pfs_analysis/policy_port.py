"""The port through which curation consumes policy verdicts.

**S11 owns policy. This module owns nothing but the shape of the question.** Policy says
*may not*; curation decides *which of the allowed ones* (`docs/08 §3`). Nothing here ranks,
scores or selects, and nothing in `curation.py` re-decides a verdict this port returned.

`PolicyEngine` and `PolicyFlag` are now the real contract types (S1 accepted the CCR in
`docs/ccr/analysis-vision-and-policy-gaps.md`); this module re-exports them so curation has
one import surface, and it defines no protocol of its own. The engine screens `PhotoFacts`,
built by `PhotoAnalysis.to_photo_facts()`, which is why nothing here needs to know the
engine's internals.

`TopicPolicyEngine` remains as a second stand-in alongside `pfs_contracts.fakes.
FakePolicyEngine`, and it earns its place: the contract fake screens *declared* topics, so it
is blind to a photo whose VLM tagged no topic at all. This one keyword-matches the tenant
`PolicyPack`'s `exclusion_topics` and `content_bans` over the description, which is the
fallback path for exactly that case.

**It flags nothing the pack did not ask for.** A bare `PolicyPack()` now excludes nothing and
bans nothing, so a default-constructed pack yields no topic or ban flags at all — the vocabulary
below is there to *detect*, and the pack decides whether detection excludes. The one rule that
used to fire regardless of the pack, `tone_unclassified`, is now reported at COSMETIC severity
instead of blocking: our vision model being unsure about a user's photo is not grounds for the
product to drop it (`docs/05 §2.1`, revised 2026-08-20).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.policy import (
    BRAND_DAIRY,
    ContentBan,
    ContentBanSpec,
    ExclusionTopic,
    ExclusionTopicSpec,
    PolicyPack,
    ban_id,
    topic_id,
)
from pfs_contracts.domain.values import PhotoFacts, PolicyFlag
from pfs_contracts.protocols import PolicyEngine


def flag_excludes(flag: PolicyFlag) -> bool:
    """Does this verdict still keep the photo out?

    Blocking and not overridden. The contract's `PolicyFlag` carries no such property, and
    two consumers reading `severity`/`overridden_by` slightly differently is how an override
    silently stops working — so the reading lives in one function.
    """
    return flag.severity is Severity.BLOCKING and flag.overridden_by is None


#: Surface vocabulary per exclusion topic. Terms are matched as whole words (or whole
#: phrases) against the analysis text — never as character substrings, so "drill" does not
#: match "drilled" and "arms" does not match "warmspot". Same reasoning as AC-C-03c.
#:
#: Every list traces to a class present in the reference folder: Holocaust Remembrance Day
#: and Memorial Day (image139/140/141), an IDF unit visit (image122), CPR and hazmat drills
#: (image1-7), a breast-cancer awareness event (image50) and a somber ceremony (image52).
TOPIC_TERMS: dict[str, tuple[str, ...]] = {
    "memorial": (
        "memorial", "memorial day", "yom hazikaron", "remembrance ceremony", "fallen",
        "fallen soldiers", "cemetery", "grave", "gravestone", "wreath", "memorial candle",
        "yizkor", "moment of silence", "silence siren", "bereaved",
    ),
    "remembrance": (
        "remembrance", "remembrance day", "commemoration", "commemorative", "in memory",
        "memorial wall", "candle lighting", "six candles",
    ),
    "holocaust": (
        "holocaust", "shoah", "yom hashoah", "survivor", "survivors", "auschwitz",
        "yellow star", "ghetto",
    ),
    "military_visit": (
        "military", "military visit", "soldier", "soldiers", "idf", "army", "uniformed unit",
        "unit visit", "combat", "brigade", "rifle", "rifles", "camouflage", "beret",
        "dog tags", "armoured", "tank",
    ),
    "medical": (
        "medical", "cpr", "resuscitation", "defibrillator", "aed", "first aid", "paramedic",
        "medic", "ambulance", "stretcher", "hospital", "training mannequin", "iv drip",
        "blood pressure cuff",
    ),
    "safety_drill": (
        "safety drill", "drill", "evacuation", "evacuation drill", "fire drill",
        "fire extinguisher", "hazmat", "hazmat suit", "gas mask", "respirator",
        "safety harness", "emergency exercise", "muster point",
    ),
    "sensitive_health_cause": (
        "awareness", "awareness day", "awareness event", "breast cancer", "cancer",
        "pink ribbon", "ribbon pin", "oncology", "fundraiser", "charity walk", "diagnosis",
        "screening",
    ),
    "ceremony_somber": (
        "eulogy", "eulogies", "plaque unveiling", "flag at half mast", "half mast",
        "mourning", "funeral", "condolence", "solemn ceremony", "prayer service",
        "standing in silence",
    ),
}

#: Surface vocabulary per content ban. These are the same bans stage ⑩ re-checks on output
#: frames — a source photo containing one is excluded here, before it can seed a clip.
CONTENT_BAN_TERMS: dict[str, tuple[str, ...]] = {
    "non_kosher_food": (
        "pork", "bacon", "ham", "shrimp", "prawn", "shellfish", "lobster", "crab",
        "cheeseburger", "pepperoni", "meat and cheese", "meat with cheese",
    ),
    "alcohol": (
        "beer", "wine", "whiskey", "vodka", "champagne", "cocktail", "liquor", "bottle of wine",
    ),
    "competitor_brands": (
        "competitor", "competitor logo", "competing brand",
    ),
}


def _normalized_text(facts: PhotoFacts) -> str:
    parts = [
        facts.setting,
        facts.caption,
        *facts.objects,
        *facts.text_in_image,
        *facts.topics,
        *(p.descriptor for p in facts.people),
    ]
    return " | " + " | ".join(p.replace("_", " ").lower() for p in parts) + " | "


def _matches(text: str, term: str) -> bool:
    """Whole-word (or whole-phrase) match, tolerating a plural on the last word.

    Word-level, never character-level: "drill" must match "cpr drill" and "cpr drills" but
    not "drilled" or "windmill". The character-substring version of this check is the same
    mistake AC-C-03c documents on the validator side.
    """
    stem = re.escape(term.replace("_", " "))
    return re.search(rf"(?<![a-z0-9]){stem}(?:e?s)?(?![a-z0-9])", text) is not None


def _topic_vocabulary(topic: ExclusionTopicSpec, fallback: dict[str, tuple[str, ...]]) -> tuple[
    str, ...
]:
    """The pack's own keywords UNIONED with this module's fallback table.

    Union rather than override: a tenant listing three keywords means "also these", not "only
    these", and reading it as a replacement would silently narrow a rule the tenant explicitly
    asked for. The pack chose the topic; the union is about detecting it well.
    """
    supplied = topic.keywords if isinstance(topic, ExclusionTopic) else ()
    return tuple(dict.fromkeys(supplied + fallback.get(topic_id(topic), ())))


def _ban_vocabulary(ban: ContentBanSpec, fallback: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    supplied = ban.phrases if isinstance(ban, ContentBan) else ()
    return tuple(dict.fromkeys(supplied + fallback.get(ban_id(ban), ())))


def _explain(supplied_reason: str, default: str, evidence: list[str]) -> str:
    """The pack's `reason` verbatim when it has one, plus what was actually seen.

    Gate A shows this string; the contract puts `reason` on the topic precisely so no section
    composes the sentence itself. The evidence is appended rather than substituted because an
    override is only knowing if the user can see what triggered it, and `PolicyFlag` has no
    separate evidence field to put it in.
    """
    head = supplied_reason.strip() or default
    return f"{head} — saw {', '.join(repr(e) for e in evidence)}" if evidence else head


@dataclass
class TopicPolicyEngine:
    """Wave-1 stand-in for S11's engine. Reads the tenant pack; adds no rules of its own.

    Handles both `PolicyPack` shapes: a bare topic id (detection lives in the fallback
    lexicons below) and a full `ExclusionTopic` carrying `keywords`, `tones` and a
    user-facing `reason`.
    """

    pack: PolicyPack = field(default_factory=lambda: BRAND_DAIRY)
    topic_terms: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(TOPIC_TERMS))
    ban_terms: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(CONTENT_BAN_TERMS))

    @property
    def pack_id(self) -> str:
        return self.pack.pack_id

    def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
        text = _normalized_text(facts)
        flags: list[PolicyFlag] = []
        if facts.tone is None:
            # Reported, not decided. This flag used to be BLOCKING/auto_excluded because
            # `docs/05 §2.1` required an unclassified photo to be excluded; that rule was
            # reversed on 2026-08-20 — excluding a user's own photo because our classifier was
            # unsure is the product overruling its user on a guess. The detector stays and the
            # sentence stays; only the verdict changed. `flag_excludes()` is False at COSMETIC,
            # so curation records it and keeps the photo.
            flags.append(
                PolicyFlag(
                    rule_id="tone_unclassified",
                    severity=Severity.COSMETIC,
                    reason="the tone of this photo could not be classified",
                    auto_excluded=False,
                )
            )

        for topic in self.pack.exclusion_topics:
            tid = topic_id(topic)
            vocabulary = _topic_vocabulary(topic, self.topic_terms)
            hits = sorted(t for t in vocabulary if _matches(text, t))
            # A tone listed on the topic fires on its own: `ceremony_somber` is a TONE-only
            # exclusion, and requiring a keyword too would make it depend on the fallback
            # lexicon — the false-negative class AC-G-08 forbids.
            tone_hit = (
                isinstance(topic, ExclusionTopic)
                and facts.tone is not None
                and facts.tone.value in topic.tones
            )
            if hits or tone_hit:
                evidence = hits + ([f"tone {facts.tone.value}"] if tone_hit else [])
                flags.append(
                    PolicyFlag(
                        rule_id=f"exclusion_topic:{tid}",
                        severity=Severity.BLOCKING,
                        reason=_explain(
                            topic.reason if isinstance(topic, ExclusionTopic) else "",
                            f"appears to be {tid.replace('_', ' ')}",
                            evidence,
                        ),
                        auto_excluded=True,
                    )
                )

        for ban in self.pack.content_bans:
            bid = ban_id(ban)
            vocabulary = _ban_vocabulary(ban, self.ban_terms)
            hits = sorted(t for t in vocabulary if _matches(text, t))
            # Co-occurrence: meat plus dairy is non-kosher while neither half is banned alone,
            # which is exactly how the rejected cheeseburger reads. An id cannot express that,
            # so a combination is the only way `non_kosher_food` is enforceable at all.
            combos = ban.combinations if isinstance(ban, ContentBan) else ()
            matched_combos = [
                combo for combo in combos if all(_matches(text, term) for term in combo)
            ]
            if hits or matched_combos:
                evidence = hits + [" + ".join(combo) for combo in matched_combos]
                flags.append(
                    PolicyFlag(
                        rule_id=f"content_ban:{bid}",
                        severity=Severity.BLOCKING,
                        reason=_explain(
                            ban.reason if isinstance(ban, ContentBan) else "",
                            f"contains banned content {bid.replace('_', ' ')}",
                            evidence,
                        ),
                        auto_excluded=True,
                    )
                )

        return tuple(flags)


@dataclass
class NullPolicyEngine:
    """Says nothing about any photo. Curation's behaviour with policy stubbed out entirely.

    It exists to isolate a property of *curation*, not of policy: with no verdicts at all, the
    only thing that can still exclude a photo is the tone gate the active `PolicyPack` asked
    for, plus the mechanical quality floor. That is what the corpus tests use it for — proving
    which exclusions are the *pack's* and which are curation's own, now that neither fires
    unconditionally.

    Never build against this. A fake more permissive than reality is a lie nine sections
    inherit; this one is quarantined to that single argument.

    **Do not delete this as dead code.** It is only referenced from tests, which is what it
    looks like when a conformance suite is being tested for teeth: without an engine that
    fails `PolicyEngineConformance`, "the fake passes the suite" proves the suite is
    satisfiable, not that it discriminates. Kept at S1's explicit request.
    """

    pack_id: str = "null"

    def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
        return ()


__all__ = [
    "CONTENT_BAN_TERMS",
    "TOPIC_TERMS",
    "NullPolicyEngine",
    "PolicyEngine",
    "PolicyFlag",
    "TopicPolicyEngine",
    "flag_excludes",
]
