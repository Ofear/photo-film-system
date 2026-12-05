"""Curation verdicts — the highest-risk automated step in the system (`docs/05 §2`).

The reference folder held Holocaust Remembrance Day, Memorial Day, an IDF unit visit, CPR
and hazmat drills and a breast-cancer awareness event mixed in with party photos. A "pick
the best photos" ranker would place any of them between two party shots.

This module only produces verdicts. It never ranks and never selects — that is S3's job,
which consumes these verdicts.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from pfs_contracts.domain.enums import Severity, Tone
from pfs_contracts.domain.values import PhotoFacts

from .lexicon import find_phrase_in_any as _find
from .lexicon import normalize_phrase
from .packs import ExclusionTopic, PolicyPackSpec
from .verdicts import PolicyDecision, PolicyFlag, PolicyVerdict, verdict

#: Rule-id prefix for a pack exclusion. The topic id is appended so a Gate-A UI can group
#: and explain them without parsing the reason string.
EXCLUSION_PREFIX = "PACK-EXCLUSION"
RULE_TONE = "PACK-TONE"

#: Not a pack rule. `PhotoFacts.tone is None` means the classifier could not place the photo,
#: and the contract is explicit that this MUST exclude rather than default to safe, so this
#: one fires for every tenant — including a pack that declares no accepted tones at all.
RULE_TONE_UNCLASSIFIED = "POLICY-TONE-UNCLASSIFIED"


class PhotoObservation(BaseModel):
    """What the VLM saw in one photo, as far as policy is concerned.

    `tone` is a first-class field, not a derived score (`docs/05 §2.2`). It is carried here as
    a plain string so a tenant lexicon can name a tone the `Tone` enum does not have; an
    empty string is the unclassified case, i.e. `PhotoFacts.tone is None`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    photo_id: str
    caption: str = ""
    tone: str = ""
    topics: tuple[str, ...] = ()
    objects: tuple[str, ...] = ()
    text_in_image: tuple[str, ...] = ()
    setting: str = ""
    faces_visible: bool = False

    @classmethod
    def from_photo_facts(
        cls,
        facts: PhotoFacts,
        *,
        tone: Tone | str | None = None,
        caption: str | None = None,
        topics: Iterable[str] | None = None,
        text_in_image: Iterable[str] | None = None,
    ) -> PhotoObservation:
        """Adapt the shared contract type. Each keyword defaults to the value on `facts`.

        `facts.tone is None` becomes the empty string, which is the unclassified case here —
        the mapping must not invent a tone, because the whole point of `None` is that nobody
        could place this photo.
        """
        resolved_tone = facts.tone if tone is None else tone
        return cls(
            photo_id=facts.photo_id,
            caption=facts.caption if caption is None else caption,
            tone="" if resolved_tone is None else str(resolved_tone),
            topics=facts.topics if topics is None else tuple(topics),
            objects=facts.objects,
            text_in_image=(
                facts.text_in_image if text_in_image is None else tuple(text_in_image)
            ),
            setting=facts.setting,
            faces_visible=bool(facts.visible_people),
        )

    @property
    def searchable(self) -> tuple[str, ...]:
        """Every text a topic keyword may match against."""
        return (self.caption, self.setting, self.tone, *self.objects, *self.text_in_image)


def _topic_hit(topic: ExclusionTopic, obs: PhotoObservation) -> str | None:
    """Evidence string for why this topic fired, or None."""
    declared = {normalize_phrase(t) for t in obs.topics}
    if normalize_phrase(topic.id) in declared:
        return f"topic={topic.id}"
    hit = _find(obs.searchable, topic.keywords)
    if hit is not None:
        phrase, text = hit
        return f"matched {phrase!r} in {text!r}"
    if topic.tones and normalize_phrase(obs.tone) in {normalize_phrase(t) for t in topic.tones}:
        return f"tone={obs.tone}"
    return None


def screen_photo(pack: PolicyPackSpec, obs: PhotoObservation) -> PolicyVerdict:
    """Verdict for one photo. EXCLUDE on any pack exclusion or on an unaccepted tone.

    Conservative bias (`docs/05 §2.1`): an ambiguous or unclassified tone excludes. The cost
    of a wrongly excluded photo is one missing face; the cost of a wrongly included one is
    an incident. Every flag is overridable by a human at Gate A, and the override is
    recorded on the flag.
    """
    flags: list[PolicyFlag] = []
    for topic in pack.topics:
        evidence = _topic_hit(topic, obs)
        if evidence is not None:
            flags.append(
                PolicyFlag(
                    rule_id=f"{EXCLUSION_PREFIX}:{topic.id}",
                    subject_id=obs.photo_id,
                    reason=f"excluded: {topic.reason}",
                    evidence=evidence,
                    severity=Severity.BLOCKING,
                )
            )
    tone_flag = _tone_flag(pack, obs)
    if tone_flag is not None:
        flags.append(tone_flag)
    return verdict(obs.photo_id, tuple(flags), blocked_as=PolicyDecision.EXCLUDE)


def _tone_flag(pack: PolicyPackSpec, obs: PhotoObservation) -> PolicyFlag | None:
    """Two distinct rules, because they belong to different owners.

    An *unclassified* tone is now **reported, not excluded** (reversed 2026-08-20). It used to
    exclude for everyone, on the contract's old conservative bias. Dropping a user's own
    photograph because our classifier was unsure about it is the product overruling them on a
    guess — so the flag stays, at COSMETIC, and Gate A shows it. An *unaccepted* tone remains
    pack taste: `somber` is excluded for the dairy tenant and correct for the remembrance tenant,
    and that one still stops, because the tenant asked for it.
    """
    tone = normalize_phrase(obs.tone)
    if not tone:
        return PolicyFlag(
            rule_id=RULE_TONE_UNCLASSIFIED,
            subject_id=obs.photo_id,
            reason="the tone of this photo could not be classified — please take a look",
            evidence="tone is unset",
            severity=Severity.COSMETIC,
        )
    if not pack.allowed_tones or tone in {normalize_phrase(t) for t in pack.allowed_tones}:
        return None
    return PolicyFlag(
        rule_id=RULE_TONE,
        subject_id=obs.photo_id,
        reason=f"excluded: tone {obs.tone!r} is not one this tenant accepts",
        evidence=f"allowed tones: {', '.join(pack.allowed_tones)}",
        severity=Severity.BLOCKING,
    )


def screen_photos(
    pack: PolicyPackSpec, observations: Iterable[PhotoObservation]
) -> tuple[PolicyVerdict, ...]:
    return tuple(screen_photo(pack, obs) for obs in observations)


def excluded_photo_ids(verdicts: Iterable[PolicyVerdict]) -> tuple[str, ...]:
    """Convenience for S3: the ids it must drop, after any Gate-A overrides."""
    return tuple(v.subject_id for v in verdicts if not v.is_allowed)
